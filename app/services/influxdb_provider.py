"""InfluxDB-backed metrics provider for governance pillars.

Reads real time-series data from InfluxDB; returns COMING_SOON _meta
for pillars that do not yet have real measurements (no fake numbers).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

import structlog

from app.services.mock_data import MockMetricsProvider
from itgov.utils.cache_swr import CacheSWR

if TYPE_CHECKING:
    from influxdb_client import InfluxDBClient

log = structlog.get_logger(__name__)

# SLA/CSAT do Zendesk na Visão Geral, Pilares e Relatórios: 6 chamadas à API
# (~7 s) a cada página sem cache. Servido do cache com atualização em fundo;
# ``{}`` (Zendesk desligado ou erro) não substitui um valor bom.
_cache_zendesk_sla: CacheSWR[dict[str, Any]] = CacheSWR("provider.zendesk_sla", 300, valido=bool)

# Scoring constants — tunable via env or ADR when baselines are established
_IDEAL_PR_MONTH = 40  # PRs/month considered 100% delivery pace
_IDEAL_MERGE_HOURS = 8.0  # avg merge time (h) considered excellent
_EXPECTED_HOSTS = 150  # baseline for 100% monitoring coverage
_PENALTY_DISASTER = 20.0  # score penalty per disaster-severity incident
_PENALTY_HIGH = 5.0  # score penalty per high-severity incident
_MIN_UPTIME_PCT = 99.5  # below = availability degraded
_MIN_BACKUP_COVERAGE_PCT = 95.0  # below = backup coverage concern

_COMING_SOON_ETA_STRATEGIC = "Sprint 13 - PMO"
_COMING_SOON_ETA_RESOURCE = "Sprint 13 - Intune/M365"


def _pr_velocity_score(count: int) -> float:
    return round(min(100.0, count / _IDEAL_PR_MONTH * 100), 1)


def _merge_time_score(avg_hours: float) -> float:
    if avg_hours <= _IDEAL_MERGE_HOURS:
        return 100.0
    return round(max(0.0, 100.0 - (avg_hours - _IDEAL_MERGE_HOURS) * 3), 1)


def _last_collected_from(rows: list[dict[str, Any]]) -> datetime | None:
    """Return the most recent _time from InfluxDB rows (real timestamp, not now())."""
    times = [r["_time"] for r in rows if r.get("_time") is not None]
    return max(times) if times else None


class InfluxDBMetricsProvider:
    """Governance metrics sourced from InfluxDB with COMING_SOON for unmeasured pillars.

    Args:
        url: InfluxDB base URL.
        token: InfluxDB auth token.
        org: InfluxDB organisation name.
        bucket_raw: Raw-resolution bucket name.
    """

    def __init__(
        self,
        url: str | None = None,
        token: str | None = None,
        org: str | None = None,
        bucket_raw: str | None = None,
    ) -> None:
        from app.config import get_settings

        cfg = get_settings().influx
        self._url = url or cfg.url
        self._token = token or cfg.token.get_secret_value()
        self._org = org or cfg.org
        self._bucket_raw = bucket_raw or cfg.bucket_raw
        self._mock = MockMetricsProvider()
        self.__client: InfluxDBClient | None = None

    @property
    def _client(self) -> InfluxDBClient:
        if self.__client is None:
            from influxdb_client import InfluxDBClient

            self.__client = InfluxDBClient(
                url=self._url,
                token=self._token,
                org=self._org,
            )
        return self.__client

    def _query(self, flux: str) -> list[dict[str, Any]]:
        """Execute a Flux query and return records as plain dicts."""
        try:
            tables = self._client.query_api().query(flux, org=self._org)
            rows = []
            for table in tables:
                for record in table.records:
                    rows.append(dict(record.values))
            return rows
        except Exception as exc:
            log.warning("influxdb_query_failed", error=str(exc))
            return []

    # ── Public pillar methods ────────────────────────────────────────────────

    def get_performance_metrics(self) -> dict[str, Any]:
        """Performance Measure: real availability + coverage from gov_zabbix_disponibilidade."""
        disp = self._zabbix_disp_stats()

        if not disp:
            log.warning("zabbix_disp_no_data_performance", fallback="coming_soon")
            mock = self._mock.get_performance_metrics()
            mock["_meta"] = {
                "data_source": "coming_soon",
                "last_collected": None,
                "collector_eta": "Aguardando dados Zabbix",
            }
            return mock

        uptime_pct = disp.get("uptime_pct", 0.0)
        hosts_down = disp.get("hosts_down", 0)
        total = disp.get("total_monitorado", 0)
        coverage_raw = round(min(100.0, total / _EXPECTED_HOSTS * 100), 1)

        log.info(
            "performance_metrics_from_zabbix_disp",
            uptime_pct=uptime_pct,
            hosts_down=hosts_down,
            total_monitorado=total,
            coverage=coverage_raw,
        )

        return {
            "_meta": {
                "data_source": "live",
                "last_collected": disp.get("_time"),
                "collector_eta": None,
            },
            "previous_score": None,
            "components": [
                {
                    "id": "availability",
                    "label": "Disponibilidade de sistemas críticos",
                    "value": round(min(100.0, uptime_pct), 1),
                    "raw_value": hosts_down,
                    "unit": "hosts down",
                    "source": "zabbix",
                    "weight": 3.0,
                    "trend": "stable",
                },
                {
                    "id": "monitoring_coverage",
                    "label": "Cobertura de monitoramento",
                    "value": coverage_raw,
                    "raw_value": total,
                    "unit": "hosts",
                    "source": "zabbix",
                    "weight": 1.5,
                    "trend": "stable",
                },
                _componente_mttr(_cache_zendesk_sla.get(self._zendesk_sla_stats).get("mttr_hours")),
                {
                    "id": "change_success_rate",
                    "label": "Taxa de sucesso de mudanças",
                    "value": 87.0,
                    "raw_value": None,
                    "unit": "%",
                    "source": "coming_soon",
                    "weight": 2.0,
                    "trend": "stable",
                },
            ],
        }

    def get_risk_metrics(self) -> dict[str, Any]:
        """Risk Management: Zabbix incidents + risk score + Acronis backup + Entra MFA."""
        zabbix = self._zabbix_stats()
        entra = self._entra_stats()
        zabbix_risk = self._zabbix_risk_stats()
        acronis = self._acronis_stats()

        if not zabbix:
            log.warning("zabbix_no_data_risk", fallback="coming_soon")
            mock = self._mock.get_risk_metrics()
            mock["_meta"] = {
                "data_source": "coming_soon",
                "last_collected": None,
                "collector_eta": "Aguardando dados Zabbix",
            }
            return mock

        disaster = zabbix.get("disaster", 0)
        high = zabbix.get("high", 0)
        hosts = zabbix.get("hosts", 0)
        incidents_raw = disaster + high
        incidents_score = round(max(0.0, 100.0 - disaster * _PENALTY_DISASTER - high * _PENALTY_HIGH), 1)

        components: list[dict[str, Any]] = [
            {
                "id": "incidents_critical",
                "label": "Incidentes críticos no mês",
                "value": incidents_score,
                "raw_value": float(incidents_raw),
                "unit": "score",
                "source": "zabbix",
                "weight": 1.5,
                "trend": "stable",
            },
        ]

        last_collected = zabbix.get("_time")
        data_source = "live"

        if entra:
            mfa_pct = entra.get("mfa_enabled_pct", 0.0)
            components.append(
                {
                    "id": "mfa_adoption",
                    "label": "Adoção de MFA",
                    "value": round(float(mfa_pct), 1),
                    "raw_value": float(mfa_pct),
                    "unit": "%",
                    "source": "entra_id",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )
            entra_time = entra.get("_time")
            if entra_time and last_collected:
                last_collected = max(last_collected, entra_time)
            elif entra_time:
                last_collected = entra_time
        else:
            components.append(
                {
                    "id": "mfa_adoption",
                    "label": "Adoção de MFA",
                    "value": 0.0,
                    "raw_value": None,
                    "unit": "%",
                    "source": "coming_soon",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )

        # Zabbix risk score (pre-calculated by collector across all severity levels)
        if zabbix_risk:
            zr_score = round(zabbix_risk.get("score", 0.0), 1)
            components.append(
                {
                    "id": "risk_score_zabbix",
                    "label": "Score de risco Zabbix",
                    "value": zr_score,
                    "raw_value": float(zabbix_risk.get("total_problemas", 0)),
                    "unit": "score",
                    "source": "zabbix",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )
            zr_time = zabbix_risk.get("_time")
            if zr_time and last_collected:
                last_collected = max(last_collected, zr_time)
            elif zr_time:
                last_collected = zr_time
        else:
            components.append(
                {
                    "id": "risk_score_zabbix",
                    "label": "Score de risco Zabbix",
                    "value": 60.0,
                    "raw_value": None,
                    "unit": "score",
                    "source": "coming_soon",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )

        # Acronis backup coverage (real data from gov_acronis_protection)
        if acronis:
            protected = acronis.get("protected_machines", 0)
            total_m = acronis.get("total_machines", 0)
            backup_pct = round(protected / total_m * 100, 1) if total_m else 0.0
            components.append(
                {
                    "id": "backup_coverage",
                    "label": "Cobertura de Proteção (Acronis)",
                    "value": backup_pct,
                    "raw_value": float(protected),
                    "unit": "máquinas protegidas",
                    "source": "acronis",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )
            acr_time = acronis.get("_time")
            if acr_time and last_collected:
                last_collected = max(last_collected, acr_time)
            elif acr_time:
                last_collected = acr_time
        else:
            backup_pct = None
            components.append(
                {
                    "id": "backup_coverage",
                    "label": "Cobertura de Proteção (Acronis)",
                    "value": 95.0,
                    "raw_value": None,
                    "unit": "%",
                    "source": "coming_soon",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )

        # Remaining components without real sources
        components.extend(
            [
                {
                    "id": "critical_vulns",
                    "label": "Vulnerabilidades críticas abertas",
                    "value": 58.0,
                    "raw_value": None,
                    "unit": "score",
                    "source": "coming_soon",
                    "weight": 3.0,
                    "trend": "stable",
                },
                {
                    "id": "patch_compliance",
                    "label": "Conformidade de patches",
                    "value": 74.0,
                    "raw_value": None,
                    "unit": "%",
                    "source": "coming_soon",
                    "weight": 2.5,
                    "trend": "stable",
                },
            ]
        )

        log.info(
            "risk_metrics_assembled",
            hosts=hosts,
            disaster=disaster,
            high=high,
            incidents_score=incidents_score,
            zabbix_risk_score=zabbix_risk.get("score") if zabbix_risk else None,
            backup_pct=backup_pct,
            entra_available=bool(entra),
            acronis_available=bool(acronis),
        )

        return {
            "_meta": {
                "data_source": data_source,
                "last_collected": last_collected,
                "collector_eta": None,
            },
            "previous_score": None,
            "components": components,
        }

    def get_value_metrics(self) -> dict[str, Any]:
        """Value Delivery: GitHub PR velocity + Zabbix SLA + Zendesk SLA/CSAT."""
        zabbix = self._zabbix_stats()
        pr_count, avg_hours = self._github_pr_stats()
        zendesk = _cache_zendesk_sla.get(self._zendesk_sla_stats)

        components: list[dict[str, Any]] = []
        last_collected: datetime | None = None
        has_real_data = False

        if zabbix:
            hosts = zabbix.get("hosts", 0)
            disaster = zabbix.get("disaster", 0)
            high = zabbix.get("high", 0)
            sla_raw = round((hosts - disaster - high) / hosts * 100, 2) if hosts else 0.0
            components.append(
                {
                    "id": "sla_compliance",
                    "label": "Conformidade de SLA geral",
                    "value": round(min(100.0, sla_raw), 1),
                    "raw_value": sla_raw,
                    "unit": "%",
                    "source": "zabbix",
                    "weight": 3.0,
                    "trend": "stable",
                }
            )
            last_collected = zabbix.get("_time")
            has_real_data = True

        if pr_count > 0:
            velocity = _pr_velocity_score(pr_count)
            merge = _merge_time_score(avg_hours) if avg_hours is not None else 50.0
            components.extend(
                [
                    {
                        "id": "pr_velocity",
                        "label": "Velocidade de entrega (PRs/mês)",
                        "value": velocity,
                        "raw_value": float(pr_count),
                        "unit": "PRs",
                        "source": "github",
                        "weight": 1.5,
                        "trend": "stable",
                    },
                    {
                        "id": "pr_merge_time",
                        "label": "Tempo médio de merge",
                        "value": merge,
                        "raw_value": round(avg_hours, 1) if avg_hours else None,
                        "unit": "h",
                        "source": "github",
                        "weight": 1.0,
                        "trend": "up",
                    },
                ]
            )
            has_real_data = True

        # Zendesk SLA compliance
        if zendesk:
            zdsk_compliance = zendesk.get("compliance_pct")
            if zdsk_compliance is not None:
                components.append(
                    {
                        "id": "ticket_resolution_rate",
                        "label": "Taxa de resolução no prazo (SLA Zendesk)",
                        "value": round(float(zdsk_compliance), 1),
                        "raw_value": float(zdsk_compliance),
                        "unit": "%",
                        "source": "zendesk",
                        "weight": 2.0,
                        "trend": "stable",
                    }
                )
                has_real_data = True
            csat = zendesk.get("csat_pct")
            csat_sample = zendesk.get("csat_sample", 0)
            if csat is not None and csat_sample > 0:
                components.append(
                    {
                        "id": "user_satisfaction",
                        "label": "Satisfação dos usuários (CSAT Zendesk)",
                        "value": round(float(csat), 1),
                        "raw_value": float(csat),
                        "unit": "%",
                        "source": "zendesk",
                        "weight": 1.0,
                        "trend": "stable",
                    }
                )
            else:
                components.append(
                    {
                        "id": "user_satisfaction",
                        "label": "Satisfação dos usuários (CSAT Zendesk)",
                        "value": 76.0,
                        "raw_value": None,
                        "unit": "%",
                        "source": "coming_soon",
                        "weight": 1.0,
                        "trend": "stable",
                    }
                )
        else:
            components.extend(
                [
                    {
                        "id": "ticket_resolution_rate",
                        "label": "Taxa de resolução no prazo",
                        "value": 85.0,
                        "raw_value": None,
                        "unit": "%",
                        "source": "coming_soon",
                        "weight": 2.0,
                        "trend": "stable",
                    },
                    {
                        "id": "user_satisfaction",
                        "label": "Satisfação dos usuários (NPS TI)",
                        "value": 76.0,
                        "raw_value": None,
                        "unit": "%",
                        "source": "coming_soon",
                        "weight": 1.0,
                        "trend": "stable",
                    },
                ]
            )

        components.append(
            {
                "id": "deployment_frequency",
                "label": "Frequência de deploys",
                "value": 70.0,
                "raw_value": None,
                "unit": "deploys/mês",
                "source": "coming_soon",
                "weight": 1.0,
                "trend": "stable",
            }
        )

        log.info(
            "value_metrics_assembled",
            zabbix_available=bool(zabbix),
            pr_count=pr_count,
        )

        return {
            "_meta": {
                "data_source": "live" if has_real_data else "coming_soon",
                "last_collected": last_collected,
                "collector_eta": None,
            },
            "previous_score": None,
            "components": components,
        }

    def get_strategic_metrics(self) -> dict[str, Any]:
        """Strategic Alignment: Secure Score M365 + Entra privileged access (partial).

        Real sources:
          gov_m365_secure_score.pct          → maturidade de segurança estratégica
          gov_entra_summary.privileged_roles_count → governança de acessos privilegiados
        Coming soon: PMO (projetos alinhados, KPIs, orçamento).
        """
        secure = self._secure_score_stats()
        entra = self._entra_stats()

        if not secure and not entra:
            log.warning("strategic_no_data", fallback="coming_soon")
            mock = self._mock.get_strategic_metrics()
            mock["_meta"] = {
                "data_source": "coming_soon",
                "last_collected": None,
                "collector_eta": _COMING_SOON_ETA_STRATEGIC,
            }
            return mock

        components: list[dict[str, Any]] = []
        last_collected: datetime | None = None

        if secure:
            pct = float(secure.get("pct", 0.0))
            components.append(
                {
                    "id": "security_posture",
                    "label": "Maturidade de segurança (Secure Score M365)",
                    "value": round(pct, 1),
                    "raw_value": pct,
                    "unit": "%",
                    "source": "m365_secure_score",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )
            last_collected = secure.get("_time")

        if entra:
            roles = int(entra.get("privileged_roles_count", 0))
            # Baseline 4 roles expected; each extra = -10 pts.
            priv_score = round(max(0.0, 100.0 - max(0, roles - 4) * 10.0), 1)
            components.append(
                {
                    "id": "privileged_access",
                    "label": "Governança de acessos privilegiados",
                    "value": priv_score,
                    "raw_value": float(roles),
                    "unit": "roles",
                    "source": "entra_id",
                    "weight": 1.5,
                    "trend": "stable",
                }
            )
            entra_time = entra.get("_time")
            if entra_time and last_collected:
                last_collected = max(last_collected, entra_time)
            elif entra_time:
                last_collected = entra_time

        # PMO components — ClickUp taxa_conclusao como proxy de alinhamento estratégico
        try:
            from itgov.api.v1.pmo_clickup import get_cached_pmo

            pmo = get_cached_pmo()
            pmo_taxa = float(pmo.get("taxa_conclusao", 0.0)) if pmo.get("has_data") else None
            pmo_total = int(pmo.get("total", 0))
        except Exception:
            pmo_taxa = None
            pmo_total = 0

        if pmo_taxa is not None:
            components.append(
                {
                    "id": "pmo_alignment",
                    "label": "Projetos alinhados ao planejamento estratégico",
                    "value": round(pmo_taxa, 1),
                    "raw_value": float(pmo_total),
                    "unit": "% concluídos",
                    "source": "clickup",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )
        else:
            components.append(
                {
                    "id": "pmo_alignment",
                    "label": "Projetos alinhados ao planejamento estratégico",
                    "value": 75.0,
                    "raw_value": None,
                    "unit": "%",
                    "source": "coming_soon",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )

        components.extend(
            [
                {
                    "id": "kpi_coverage",
                    "label": "Cobertura de KPIs estratégicos",
                    "value": 68.0,
                    "raw_value": None,
                    "unit": "%",
                    "source": "coming_soon",
                    "weight": 1.5,
                    "trend": "stable",
                },
                {
                    "id": "budget_alignment",
                    "label": "Aderência orçamentária TI vs negócio",
                    "value": 79.0,
                    "raw_value": None,
                    "unit": "%",
                    "source": "coming_soon",
                    "weight": 1.0,
                    "trend": "stable",
                },
            ]
        )

        log.info(
            "strategic_metrics_assembled",
            secure_score_available=bool(secure),
            entra_available=bool(entra),
            secure_pct=secure.get("pct") if secure else None,
            privileged_roles=entra.get("privileged_roles_count") if entra else None,
        )

        return {
            "_meta": {
                "data_source": "live",
                "last_collected": last_collected,
                "collector_eta": None,
            },
            "previous_score": None,
            "components": components,
        }

    def get_resource_metrics(self) -> dict[str, Any]:
        """Resource Management: Entra identity hygiene + Secure Score M365 (partial).

        Real sources:
          gov_entra_summary.stale_accounts_90d / total_users → higiene de identidades
          gov_entra_summary.ca_policies_count               → políticas de Acesso Condicional
          gov_m365_secure_score.pct / current_score         → controles M365 implementados
        Coming soon: utilização de licenças M365 (requer m365_licenses no InfluxDB).
        """
        entra = self._entra_stats()
        secure = self._secure_score_stats()

        if not entra and not secure:
            log.warning("resource_no_data", fallback="coming_soon")
            mock = self._mock.get_resource_metrics()
            mock["_meta"] = {
                "data_source": "coming_soon",
                "last_collected": None,
                "collector_eta": _COMING_SOON_ETA_RESOURCE,
            }
            return mock

        components: list[dict[str, Any]] = []
        last_collected: datetime | None = None

        if entra:
            total = int(entra.get("total_users", 0))
            stale = int(entra.get("stale_accounts_90d", 0))
            hygiene_score = round(max(0.0, (1.0 - stale / total) * 100.0), 1) if total else 0.0
            components.append(
                {
                    "id": "identity_hygiene",
                    "label": "Higiene de identidades (contas ativas)",
                    "value": hygiene_score,
                    "raw_value": float(stale),
                    "unit": "%",
                    "source": "entra_id",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )

            ca = entra.get("ca_policies_count")
            if ca is not None:
                # 10 pts per CA policy, capped at 100.
                ca_score = round(min(100.0, ca * 10.0), 1)
                components.append(
                    {
                        "id": "conditional_access",
                        "label": "Políticas de Acesso Condicional (CA)",
                        "value": ca_score,
                        "raw_value": float(ca),
                        "unit": "políticas",
                        "source": "entra_id",
                        "weight": 1.5,
                        "trend": "stable",
                        "error": None,
                    }
                )
            else:
                components.append(
                    {
                        "id": "conditional_access",
                        "label": "Políticas de Acesso Condicional (CA)",
                        "value": 0.0,
                        "raw_value": None,
                        "unit": "políticas",
                        "source": "entra_id",
                        "weight": 1.5,
                        "trend": "stable",
                        "error": entra.get("ca_collection_error") or "Falha ao coletar — ver logs do coletor",
                    }
                )
            last_collected = entra.get("_time")

        if secure:
            pct = float(secure.get("pct", 0.0))
            current = float(secure.get("current_score", 0.0))
            components.append(
                {
                    "id": "m365_controls",
                    "label": "Controles M365 implementados (Secure Score)",
                    "value": round(pct, 1),
                    "raw_value": current,
                    "unit": "%",
                    "source": "m365_secure_score",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )
            secure_time = secure.get("_time")
            if secure_time and last_collected:
                last_collected = max(last_collected, secure_time)
            elif secure_time:
                last_collected = secure_time

        # Utilização de licenças M365 — via m365_licenses measurement
        lic_usage_pct = self._license_utilization_pct()
        if lic_usage_pct is not None:
            components.append(
                {
                    "id": "license_utilization",
                    "label": "Utilização de licenças M365",
                    "value": round(lic_usage_pct, 1),
                    "raw_value": round(lic_usage_pct, 1),
                    "unit": "%",
                    "source": "m365_licenses",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )
        else:
            components.append(
                {
                    "id": "license_utilization",
                    "label": "Utilização de licenças M365",
                    "value": 74.0,
                    "raw_value": None,
                    "unit": "%",
                    "source": "coming_soon",
                    "weight": 2.0,
                    "trend": "stable",
                }
            )

        # Caixas Exchange soft-deleted pendentes (COBIT BAI09)
        mailbox = self._exchange_mailbox_stats()
        if mailbox:
            pending = int(mailbox.get("pending_cleanup", 0))
            total_sd = int(mailbox.get("total_soft_deleted", 0))
            oldest = int(mailbox.get("oldest_days", 0))
            # 100% sem pendentes; -15 pts por caixa pendente (piso 0)
            score = round(max(0.0, 100.0 - pending * 15.0), 1)
            components.append(
                {
                    "id": "mailbox_hygiene",
                    "label": f"Caixas excluidas pendentes (BAI09) — {total_sd} total, {oldest}d mais antiga",
                    "value": score,
                    "raw_value": float(pending),
                    "unit": "pendentes >7d",
                    "source": "exchange_online",
                    "weight": 1.5,
                    "trend": "stable",
                }
            )
        else:
            components.append(
                {
                    "id": "mailbox_hygiene",
                    "label": "Caixas excluidas pendentes (BAI09)",
                    "value": 100.0,
                    "raw_value": None,
                    "unit": "pendentes >7d",
                    "source": "coming_soon",
                    "weight": 1.5,
                    "trend": "stable",
                }
            )
        mb_time = mailbox.get("_time") if mailbox else None
        if mb_time and last_collected:
            last_collected = max(last_collected, mb_time)
        elif mb_time:
            last_collected = mb_time

        log.info(
            "resource_metrics_assembled",
            entra_available=bool(entra),
            secure_score_available=bool(secure),
            stale_accounts=entra.get("stale_accounts_90d") if entra else None,
            ca_policies=entra.get("ca_policies_count") if entra else None,
            secure_pct=secure.get("pct") if secure else None,
        )

        return {
            "_meta": {
                "data_source": "live",
                "last_collected": last_collected,
                "collector_eta": None,
            },
            "previous_score": None,
            "components": components,
        }

    # ── Internal helpers ─────────────────────────────────────────────────────

    def _zabbix_stats(self) -> dict[str, Any]:
        """Return the latest Zabbix summary record from InfluxDB."""
        flux = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -1h)
  |> filter(fn: (r) => r._measurement == "gov_zabbix_summary")
  |> last()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
"""
        rows = self._query(flux)
        if not rows:
            return {}
        row = rows[-1]
        return {
            "hosts": int(row.get("hosts_total", 0)),
            "disaster": int(row.get("problems_disaster", 0)),
            "high": int(row.get("problems_high", 0)),
            "average": int(row.get("problems_average", 0)),
            "warning": int(row.get("problems_warning", 0)),
            "_time": row.get("_time"),
        }

    def _exchange_mailbox_stats(self) -> dict[str, Any]:
        """Return the latest soft-deleted mailbox record from gov_exchange_mailbox."""
        flux = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -25h)
  |> filter(fn: (r) => r._measurement == "gov_exchange_mailbox")
  |> last()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
"""
        rows = self._query(flux)
        if not rows:
            return {}
        row = rows[-1]
        return {
            "total_soft_deleted": int(row.get("total_soft_deleted", 0)),
            "pending_cleanup": int(row.get("pending_cleanup", 0)),
            "oldest_days": int(row.get("oldest_days", 0)),
            "_time": row.get("_time"),
        }

    def _entra_stats(self) -> dict[str, Any]:
        """Return the latest Entra ID summary record from InfluxDB."""
        flux = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -25h)
  |> filter(fn: (r) => r._measurement == "gov_entra_summary")
  |> last()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
"""
        rows = self._query(flux)
        if not rows:
            return {}
        row = rows[-1]
        ca_raw = row.get("ca_policies_count")
        return {
            "total_users": int(row.get("total_users", 0)),
            "guest_users": int(row.get("guest_users", 0)),
            "mfa_enabled_pct": float(row.get("mfa_enabled_pct", 0.0)),
            "stale_accounts_90d": int(row.get("stale_accounts_90d", 0)),
            "privileged_roles_count": int(row.get("privileged_roles_count", 0)),
            # None means the collector couldn't read CA policies (see
            # entra_id_collector._ca_policies_breakdown) — distinct from a
            # real 0. Do not coerce to int(..., 0) here.
            "ca_policies_count": int(ca_raw) if ca_raw is not None else None,
            "ca_collection_error": row.get("ca_collection_error"),
            "_time": row.get("_time"),
        }

    def _secure_score_stats(self) -> dict[str, Any]:
        """Return the latest Microsoft Secure Score record from InfluxDB."""
        flux = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -25h)
  |> filter(fn: (r) => r._measurement == "gov_m365_secure_score")
  |> last()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
"""
        rows = self._query(flux)
        if not rows:
            return {}
        row = rows[-1]
        return {
            "current_score": float(row.get("current_score", 0.0)),
            "max_score": float(row.get("max_score", 0.0)),
            "pct": float(row.get("pct", 0.0)),
            "active_user_count": int(row.get("active_user_count", 0)),
            "control_scores_count": int(row.get("control_scores_count", 0)),
            "_time": row.get("_time"),
        }

    def _zabbix_disp_stats(self) -> dict[str, Any]:
        """Return the latest Zabbix availability record from gov_zabbix_disponibilidade."""
        flux = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -2h)
  |> filter(fn: (r) => r._measurement == "gov_zabbix_disponibilidade")
  |> last()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
"""
        rows = self._query(flux)
        if not rows:
            return {}
        row = rows[-1]
        return {
            "uptime_pct": float(row.get("uptime_pct", 0.0)),
            "score": float(row.get("score", 0.0)),
            "hosts_up": int(row.get("hosts_up", 0)),
            "hosts_down": int(row.get("hosts_down", 0)),
            "hosts_unknown": int(row.get("hosts_unknown", 0)),
            "total_monitorado": int(row.get("total_monitorado", 0)),
            "top_host_down": str(row.get("top_host_down", "")),
            "_time": row.get("_time"),
        }

    def _zabbix_risk_stats(self) -> dict[str, Any]:
        """Return the latest Zabbix risk score from gov_zabbix_riscos."""
        flux = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -2h)
  |> filter(fn: (r) => r._measurement == "gov_zabbix_riscos")
  |> last()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
"""
        rows = self._query(flux)
        if not rows:
            return {}
        row = rows[-1]
        return {
            "score": float(row.get("score", 0.0)),
            "criticos": int(row.get("criticos", 0)),
            "altos": int(row.get("altos", 0)),
            "medios": int(row.get("medios", 0)),
            "avisos": int(row.get("avisos", 0)),
            "total_problemas": int(row.get("total_problemas", 0)),
            "incidentes_criticos": int(row.get("incidentes_criticos", 0)),
            "top_incidente": str(row.get("top_incidente", "")),
            "_time": row.get("_time"),
        }

    def _acronis_stats(self) -> dict[str, Any]:
        """Return Acronis protection coverage + risk summary from InfluxDB."""
        flux_prot = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -7d)
  |> filter(fn: (r) => r._measurement == "gov_acronis_protection")
  |> last()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
"""
        flux_risk = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -2h)
  |> filter(fn: (r) => r._measurement == "gov_acronis_risk_summary")
  |> last()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
"""
        flux_agents = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -2h)
  |> filter(fn: (r) => r._measurement == "gov_acronis_agents")
  |> filter(fn: (r) => r._field == "total")
  |> last()
"""
        prot_rows = self._query(flux_prot)
        risk_rows = self._query(flux_risk)
        if not prot_rows and not risk_rows:
            return {}
        result: dict[str, Any] = {}
        if prot_rows:
            row = prot_rows[-1]
            result.update(
                {
                    "protected_machines": int(row.get("protected_machines", 0)),
                    "total_machines": int(row.get("total_machines", 0)),
                    "_time": row.get("_time"),
                }
            )
        if risk_rows:
            row = risk_rows[-1]
            result.update(
                {
                    "offline_gt_20d": int(row.get("offline_gt_20d", 0)),
                    "incidents_total": int(row.get("incidents_total", 0)),
                    "license_issues": int(row.get("license_issues", 0)),
                }
            )
            if "_time" not in result:
                result["_time"] = row.get("_time")
            # Fallback: derive protection from gov_acronis_agents + sem_plano when
            # gov_acronis_protection measurement is absent (collector < v2 schema).
            if "protected_machines" not in result:
                sem_plano = int(row.get("sem_plano", 0))
                agents_rows = self._query(flux_agents)
                total_m = int(agents_rows[0]["_value"]) if agents_rows else 0
                if total_m:
                    result["total_machines"] = total_m
                    result["protected_machines"] = max(0, total_m - sem_plano)
        return result

    def _license_utilization_pct(self) -> float | None:
        """Return overall M365 license utilization % from m365_licenses measurement.

        Conta só licença paga, pela mesma categoria da tela de Licenças: gratuitas,
        testes e capacidade (SharePoint em GB) ficam fora. Returns None if no data.
        """
        from itgov.api.v1.m365_licenses import _assinaturas, _categoria

        flux_consumed = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -24h)
  |> filter(fn: (r) => r._measurement == "m365_licenses")
  |> filter(fn: (r) => r._field == "consumed" or r._field == "total")
  |> group(columns: ["sku_name", "_field"])
  |> last()
  |> keep(columns: ["sku_name", "_field", "_value"])
"""
        rows = self._query(flux_consumed)
        if not rows:
            return None
        by_sku: dict[str, dict] = {}
        for row in rows:
            key = str(row.get("sku_name", ""))
            if key not in by_sku:
                by_sku[key] = {}
            field = str(row.get("_field", ""))
            if field:
                by_sku[key][field] = int(row.get("_value", 0) or 0)
        assinaturas = _assinaturas()
        total_consumed = 0
        total_seats = 0
        for sku_name, sku_data in by_sku.items():
            total = sku_data.get("total", 0)
            consumed = sku_data.get("consumed", 0)
            if total == 0 or _categoria(sku_name, total, assinaturas.get(sku_name)) != "pago":
                continue
            total_consumed += consumed
            total_seats += total
        if total_seats == 0:
            return None
        return round(min(100.0, total_consumed / total_seats * 100), 1)

    def _intune_stats(self) -> dict[str, Any]:
        """Return Intune patch compliance aggregated from InfluxDB.

        Aggregation rule: sum raw fields across OS types, then divide.
        Arithmetic mean of per-OS compliance_pct is wrong (ignores fleet size).
        Staleness window: 15 h — collector runs every 6 h, so >2 missed runs = stale.
        """
        flux = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -15h)
  |> filter(fn: (r) => r._measurement == "gov_intune_patch_compliance")
  |> filter(fn: (r) => r._field == "compliant" or r._field == "total_evaluated")
  |> last()
  |> pivot(rowKey: ["os_type"], columnKey: ["_field"], valueColumn: "_value")
"""
        rows = self._query(flux)

        if not rows:
            log.info("intune_stats_stale", reason="no data in last 15h")
            return {
                "global": {"compliant": 0, "total_evaluated": 0, "compliance_pct": None},
                "by_os": [],
                "stale": True,
            }

        by_os: list[dict[str, Any]] = []
        total_compliant = 0
        total_evaluated = 0

        for row in rows:
            os_type = row.get("os_type") or "Other"
            compliant = int(row.get("compliant") or 0)
            evaluated = int(row.get("total_evaluated") or 0)
            pct = round(compliant / evaluated * 100, 1) if evaluated else None

            by_os.append(
                {
                    "os_type": os_type,
                    "compliant": compliant,
                    "total_evaluated": evaluated,
                    "compliance_pct": pct,
                }
            )
            total_compliant += compliant
            total_evaluated += evaluated

        global_pct: float | None = round(total_compliant / total_evaluated * 100, 1) if total_evaluated else None

        log.info(
            "intune_stats",
            os_count=len(by_os),
            total_compliant=total_compliant,
            total_evaluated=total_evaluated,
            pct_global=global_pct,
        )

        return {
            "global": {
                "compliant": total_compliant,
                "total_evaluated": total_evaluated,
                "compliance_pct": global_pct,
            },
            "by_os": sorted(by_os, key=lambda r: r["os_type"]),
            "stale": False,
        }

    def _patch_stats(self) -> dict[str, Any]:
        """Return AD+WinRM patch compliance summary from InfluxDB.

        Fonte: gov_patch_compliance (collector: patch_collector.py via WinRM/NTLM).
        Staleness: 15h — coleta a cada 6h, stale após 2 ciclos perdidos.
        Diferente de _intune_stats(): aqui é summary agregado (sem breakdown por OS).
        """
        flux = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -15h)
  |> filter(fn: (r) => r._measurement == "gov_patch_compliance")
  |> last()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
"""
        rows = self._query(flux)

        if not rows:
            log.info("patch_stats_stale", reason="no data in last 15h")
            return {
                "compliance_pct": None,
                "compliant": 0,
                "non_compliant": 0,
                "total_machines": 0,
                "reachable": 0,
                "unreachable": 0,
                "low_confidence": 0,
                "stale": True,
            }

        row = rows[-1]
        pct_raw = row.get("compliance_pct")

        log.info(
            "patch_stats",
            compliance_pct=pct_raw,
            total_machines=row.get("total_machines"),
            reachable=row.get("reachable"),
        )

        return {
            "compliance_pct": float(pct_raw) if pct_raw is not None else None,
            "compliant": int(row.get("compliant") or 0),
            "non_compliant": int(row.get("non_compliant") or 0),
            "total_machines": int(row.get("total_machines") or 0),
            "reachable": int(row.get("reachable") or 0),
            "unreachable": int(row.get("unreachable") or 0),
            "low_confidence": int(row.get("low_confidence") or 0),
            "stale": False,
        }

    def _github_pr_stats(self) -> tuple[int, float | None]:
        """Return (pr_count, avg_merge_hours) for the past 30 days."""
        flux = f"""
from(bucket: "{self._bucket_raw}")
  |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "gov_github_pr")
  |> filter(fn: (r) => r._field == "time_to_merge_seconds")
"""
        rows = self._query(flux)
        values = [r["_value"] for r in rows if r.get("_value") is not None]
        if not values:
            return 0, None
        avg_hours = sum(values) / len(values) / 3600
        return len(values), avg_hours

    @staticmethod
    def _zendesk_sla_stats() -> dict[str, Any]:
        """Return Zendesk SLA compliance and CSAT via live API call (no InfluxDB measurement)."""
        import config as legacy_config

        if not legacy_config.ZENDESK_ENABLED:
            return {}

        try:
            from itgov.services.zendesk_service import ZendeskService

            svc = ZendeskService(
                subdomain=legacy_config.ZENDESK_SUBDOMAIN,
                email=legacy_config.ZENDESK_EMAIL,
                api_token=legacy_config.ZENDESK_API_TOKEN,
                group_id=legacy_config.ZENDESK_GROUP_ID or None,
            )
            sla = svc.get_sla_metrics()
            csat_summary = svc.get_csat_summary()
            return {
                "compliance_pct": float(sla.compliance_pct) if sla.compliance_pct is not None else None,
                "total_open": int(sla.total_tickets),
                "breached": int(sla.breached),
                "csat_pct": float(csat_summary.csat_pct) if csat_summary.csat_pct is not None else None,
                "csat_sample": int(csat_summary.sample_size),
                "mttr_hours": sla.avg_resolution_hours,
            }
        except Exception as exc:
            log.warning("zendesk_sla_stats_failed", error=str(exc))
            return {}


# Meta de MTTR: resolução de prioridade normal do SLA Zendesk (24 h).
_MTTR_META_HORAS = 24.0


def _componente_mttr(mttr_horas: float | None) -> dict[str, Any]:
    """Componente MTTR a partir do tempo médio de resolução do Zendesk.

    Nota 100 até a meta; acima dela cai na proporção meta/MTTR (48 h = 50).
    Sem dado do Zendesk o componente fica ``coming_soon`` e sai da média.

    Args:
        mttr_horas: Média de horas entre abertura e solução (30 dias) ou None.

    Returns:
        Dict do componente no formato dos demais.
    """
    if mttr_horas is None:
        return {
            "id": "mttr",
            "label": "MTTR (tempo médio de recuperação)",
            "value": 0.0,
            "raw_value": None,
            "unit": "h",
            "source": "coming_soon",
            "weight": 2.5,
            "trend": "stable",
        }
    nota = 100.0 if mttr_horas <= _MTTR_META_HORAS else _MTTR_META_HORAS / mttr_horas * 100
    return {
        "id": "mttr",
        "label": "MTTR (tempo médio de recuperação)",
        "value": round(nota, 1),
        "raw_value": round(mttr_horas, 1),
        "unit": "h",
        "source": "zendesk",
        "weight": 2.5,
        "trend": "stable",
    }


def aquecer_zendesk_sla() -> None:
    """Carrega o SLA/CSAT do Zendesk em segundo plano (subida do worker)."""
    _cache_zendesk_sla.aquecer(InfluxDBMetricsProvider._zendesk_sla_stats)
