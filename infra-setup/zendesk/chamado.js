// Webhook Zendesk: UM chamado por incidente (trigger), fechado sozinho na recuperação.
// ES5 (Duktape): sem let/const/class/=>/includes/startsWith.
//
// Regras:
//  - Chave do incidente = external_id "zabbix-trigger-<triggerid>". Antes de abrir,
//    procura chamado com essa chave que não esteja "closed": se existir, comenta
//    nele (e reabre se estava "solved") em vez de abrir outro.
//  - Só ABRE chamado novo se a severidade for >= min_severity (padrão 4 = High).
//    Abaixo disso é "só alerta" (WhatsApp/dashboard): não abre, mas comenta se já
//    houver chamado aberto do mesmo incidente.
//  - Recuperação: comenta e marca "solved" (com responsável = assignee_id se o
//    chamado não tiver um, porque o Zendesk exige responsável para resolver).
//    Se alguém já assumiu o chamado, mantém o grupo/responsável/campos dele.
//  - Atualização/ack: só comenta no chamado do evento.
//  - O Zendesk só resolve chamado com grupo, "Equipe" e "Categoria" preenchidos:
//    a criação e a resolução enviam group_id + campos (ids nos parâmetros), com a
//    Categoria escolhida pelo grupo do host e pelo nome do problema.
//
// Retorno: JSON com as tags __zbx_zdk_issuekey/__zbx_zdk_issuelink quando há chamado.

// Retorno sem chamado. Com process_tags ligado o Zabbix exige o campo "tags"
// (com '{}' o zabbix_server loga "cannot process returned result: missing tags field").
var SEM_TAGS = JSON.stringify({tags: {}});

var Zendesk = {
    params: {},

    base: function () {
        return Zendesk.params.zendesk_url.replace(/\/+$/, '') + '/api/v2/';
    },

    request: function (method, query, data) {
        var req = new HttpRequest(),
            body = (typeof data === 'undefined') ? undefined : JSON.stringify(data),
            url = Zendesk.base() + query,
            resp;

        if (typeof Zendesk.params.HTTPProxy === 'string' && Zendesk.params.HTTPProxy.trim() !== '') {
            req.setProxy(Zendesk.params.HTTPProxy);
        }
        req.addHeader('Content-Type: application/json');
        req.addHeader('Authorization: Basic ' + btoa(Zendesk.params.zendesk_token));

        if (method === 'get') {
            resp = req.get(url);
        }
        else if (method === 'post') {
            resp = req.post(url, body);
        }
        else {
            resp = req.put(url, body);
        }

        var status = req.getStatus();
        Zabbix.log(4, '[Zendesk] ' + method.toUpperCase() + ' ' + query + ' -> HTTP ' + status);

        var parsed = null;
        if (resp !== null && resp !== '') {
            try {
                parsed = JSON.parse(resp);
            }
            catch (e) {
                parsed = null;
            }
        }
        if (status < 200 || status >= 300) {
            throw 'HTTP ' + status + ' em ' + method.toUpperCase() + ' ' + query + ': ' + String(resp).substring(0, 300);
        }
        return parsed || {};
    },

    chave: function () {
        return 'zabbix-trigger-' + Zendesk.params.trigger_id;
    },

    // Chamado do incidente que ainda aceita atualização (tudo menos "closed").
    // Prefere o mais recente.
    buscarAberto: function () {
        var r = Zendesk.request('get', 'tickets.json?external_id=' + encodeURIComponent(Zendesk.chave()));
        var lista = r.tickets || [],
            melhor = null,
            i;

        for (i = 0; i < lista.length; i++) {
            if (lista[i].status === 'closed') {
                continue;
            }
            if (melhor === null || lista[i].id > melhor.id) {
                melhor = lista[i];
            }
        }
        return melhor;
    },

    prioridade: function () {
        var p = Zendesk.params,
            nomes = ['not_classified', 'information', 'warning', 'average', 'high', 'disaster'],
            n = parseInt(p.event_nseverity, 10),
            v = (n >= 0 && n <= 5) ? p['severity_' + nomes[n]] : '';

        return (v && v !== '-') ? v : 'normal';
    },

    tags: function () {
        // {EVENT.TAGS} vem como "a:b, c:d"; Zendesk aceita tags sem espaço.
        var bruto = String(Zendesk.params.event_tags || ''),
            saida = ['zabbix'],
            partes = bruto.split(','),
            i,
            t;

        for (i = 0; i < partes.length; i++) {
            t = partes[i].replace(/^\s+|\s+$/g, '').replace(/\s+/g, '_').toLowerCase();
            if (t !== '' && t.indexOf('__zbx_') !== 0) {
                saida.push(t.substring(0, 80));
            }
        }
        return saida;
    },

    // Valor da Categoria (campo tagger) pelo grupo do host + nome do problema.
    categoria: function () {
        var p = Zendesk.params,
            t = (String(p.host_groups || '') + ' ' + String(p.event_name || p.alert_subject || '')).toLowerCase();

        if (/impressora/.test(t)) {
            return p.categoria_impressora;
        }
        if (/disk|disco|space|espa[cç]o|filesystem/.test(t)) {
            return p.categoria_disco;
        }
        if (/cftv|c[aâ]mera|camera|dvr|nvr|gravador|rede\/|switch|link|wan|icmp|media port|wi-?fi|unifi|bandwidth|interface|fortigate|central|alarme|controle de acesso/.test(t)) {
            return p.categoria_rede;
        }
        if (/servidor|server|zabbix|srv|backup|certificado|ssl|cyber|linux|windows/.test(t)) {
            return p.categoria_servidor;
        }
        return p.categoria_outros;
    },

    // group_id + Equipe + Categoria, só com os parâmetros preenchidos.
    classificacao: function () {
        var p = Zendesk.params,
            saida = {},
            campos = [],
            cat = Zendesk.categoria();

        function ok(v) {
            return v && String(v) !== '' && String(v).indexOf('{') === -1;
        }
        if (ok(p.group_id)) {
            saida.group_id = parseInt(p.group_id, 10);
        }
        if (ok(p.campo_equipe) && ok(p.equipe)) {
            campos.push({id: parseInt(p.campo_equipe, 10), value: p.equipe});
        }
        if (ok(p.campo_categoria) && ok(cat)) {
            campos.push({id: parseInt(p.campo_categoria, 10), value: cat});
        }
        if (campos.length) {
            saida.custom_fields = campos;
        }
        return saida;
    },

    // Corpo da resolução. Chamado sem responsável: vai para o grupo do Zabbix,
    // com Equipe/Categoria e o responsável padrão. Chamado que alguém já
    // assumiu: respeita grupo, responsável e campos escolhidos por ele (trocar
    // o grupo derruba o responsável que não é do grupo novo, e o Zendesk recusa
    // resolver sem responsável: HTTP 422); só completa campo obrigatório vazio.
    resolucao: function (existente) {
        var p = Zendesk.params,
            extra = Zendesk.classificacao(),
            atuais = {},
            campos = [],
            i;

        extra.status = 'solved';
        if (!existente.assignee_id) {
            if (p.assignee_id && String(p.assignee_id).indexOf('{') === -1) {
                extra.assignee_id = parseInt(p.assignee_id, 10);
            }
            return extra;
        }
        delete extra.group_id;
        for (i = 0; i < (existente.custom_fields || []).length; i++) {
            atuais[existente.custom_fields[i].id] = existente.custom_fields[i].value;
        }
        for (i = 0; i < (extra.custom_fields || []).length; i++) {
            if (!atuais[extra.custom_fields[i].id]) {
                campos.push(extra.custom_fields[i]);
            }
        }
        delete extra.custom_fields;
        if (campos.length) {
            extra.custom_fields = campos;
        }
        return extra;
    },

    link: function () {
        var p = Zendesk.params,
            z = String(p.zbxurl || '').replace(/\/+$/, '');

        return z + '/tr_events.php?triggerid=' + p.trigger_id + '&eventid=' + p.event_id;
    },

    criar: function () {
        var p = Zendesk.params,
            ticket = {
                external_id: Zendesk.chave(),
                type: p.zendesk_type || 'incident',
                status: 'new',
                subject: p.alert_subject,
                comment: {body: Zendesk.link() + '\n' + p.alert_message, public: false},
                priority: Zendesk.prioridade(),
                tags: Zendesk.tags()
            },
            extra = Zendesk.classificacao(),
            k;

        for (k in extra) {
            if (extra.hasOwnProperty(k)) {
                ticket[k] = extra[k];
            }
        }
        var r = Zendesk.request('post', 'tickets.json', {ticket: ticket});

        if (!r.ticket || !r.ticket.id) {
            throw 'Zendesk não devolveu o id do chamado criado';
        }
        return r.ticket.id;
    },

    comentar: function (id, texto, extra) {
        var ticket = {comment: {body: texto, public: false}},
            k;

        if (extra) {
            for (k in extra) {
                if (extra.hasOwnProperty(k)) {
                    ticket[k] = extra[k];
                }
            }
        }
        Zendesk.request('put', 'tickets/' + id + '.json', {ticket: ticket});
    },

    resultado: function (id) {
        var url = Zendesk.params.zendesk_url.replace(/\/+$/, '');
        return JSON.stringify({tags: {
            __zbx_zdk_issuekey: String(id),
            __zbx_zdk_issuelink: url + '/agent/tickets/' + id
        }});
    }
};

function chaveValida(v) {
    var n = parseInt(v, 10);
    return !isNaN(n) && n > 0 && String(v).indexOf('{') === -1;
}

try {
    var params = JSON.parse(value);
    Zendesk.params = params;

    if (!params.zendesk_url || !params.zendesk_token) {
        throw 'faltam zendesk_url/zendesk_token';
    }
    // Só eventos de trigger (source 0); o resto não abre chamado.
    if (String(params.event_source) !== '0') {
        return SEM_TAGS;
    }

    var minimo = parseInt(params.min_severity, 10);
    if (isNaN(minimo)) {
        minimo = 4;
    }
    var severidade = parseInt(params.event_nseverity, 10),
        recuperacao = String(params.event_value) === '0',
        atualizacao = String(params.event_update_status) === '1',
        chaveEvento = params.zendesk_issue_key,
        existente,
        id;

    if (recuperacao) {
        id = chaveValida(chaveEvento) ? chaveEvento : null;
        if (id === null) {
            // Problema "só alerta" ou chamado aberto antes: procura pelo incidente.
            existente = Zendesk.buscarAberto();
            id = existente ? existente.id : null;
        }
        if (id === null) {
            return SEM_TAGS;
        }
        if (!existente) {
            existente = Zendesk.request('get', 'tickets/' + id + '.json').ticket || {};
        }
        // "closed" não aceita mais alteração; "solved" já está resolvido.
        if (existente.status === 'closed' || existente.status === 'solved') {
            return Zendesk.resultado(id);
        }
        var extra = Zendesk.resolucao(existente);
        Zendesk.comentar(id, 'Resolvido automaticamente pelo Zabbix.\n' + params.alert_message, extra);
        return Zendesk.resultado(id);
    }

    if (atualizacao) {
        if (chaveValida(chaveEvento)) {
            Zendesk.comentar(chaveEvento, params.alert_message);
            return Zendesk.resultado(chaveEvento);
        }
        return SEM_TAGS;
    }

    // Problema novo.
    existente = Zendesk.buscarAberto();
    if (existente) {
        var reabrir = (existente.status === 'solved') ? {status: 'open'} : null;
        Zendesk.comentar(existente.id, 'Ocorreu de novo (evento ' + params.event_id + ').\n' +
            Zendesk.link() + '\n' + params.alert_message, reabrir);
        return Zendesk.resultado(existente.id);
    }
    if (isNaN(severidade) || severidade < minimo) {
        Zabbix.log(4, '[Zendesk] severidade ' + severidade + ' < ' + minimo + ': só alerta, sem chamado');
        return SEM_TAGS;
    }
    id = Zendesk.criar();
    return Zendesk.resultado(id);
}
catch (error) {
    Zabbix.log(3, '[Zendesk] ERRO: ' + error);
    throw 'Zendesk: ' + error;
}
