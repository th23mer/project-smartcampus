"""Réglages de l'application (SA-7).

Sources, de la plus prioritaire à la moins prioritaire :
1. arguments passés au constructeur (tests) ;
2. variables d'environnement (`APP_ENV`, `DATABASE_URL`…) ;
3. fichiers `.env` (jamais commités) : celui de la racine du dépôt (partagé avec Docker
   Compose, SA-16), puis `backend/.env` qui le surcharge ;
4. fichier YAML non secret `backend/config/app.yaml` ;
5. valeurs par défaut ci-dessous.

Les secrets (identifiants de base, clés d'API) ne viennent que des sources 2 et 3.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, HttpUrl, SecretStr, computed_field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from app.config.loader import load_yaml_config

BACKEND_DIR: Path = Path(__file__).resolve().parents[2]
REPO_DIR: Path = BACKEND_DIR.parent

AppEnv = Literal["dev", "test", "staging", "prod"]

#: Environnements où l'authentification simulée par en-têtes `X-Dev-*` est permise.
DEV_AUTH_ENVS: frozenset[str] = frozenset({"dev", "test"})


class EquivalenceSettings(BaseModel):
    """Comparaison des équivalences (SA-71) : poids et seuils du calcul fait par le code.

    Valeurs dans `config/app.yaml`, **à valider par l'équipe pédagogique**.
    """

    weight_content: float = Field(gt=0)
    weight_competencies: float = Field(ge=0)
    weight_credits: float = Field(ge=0)
    weight_hours: float = Field(ge=0)
    #: Similarité (cosinus) minimale pour proposer une correspondance entre deux matières.
    pair_min_similarity: float = Field(ge=0, le=1)
    #: Contenus comparés mais plus éloignés que ce score : ni « equivalent » ni « partial ».
    content_min_score: float = Field(ge=0, le=1)
    #: Score minimal des propositions « equivalent » et « partial ».
    equivalent_min_score: float = Field(ge=0, le=1)
    partial_min_score: float = Field(ge=0, le=1)
    #: Part des crédits d'une matière « partial » comptée dans le taux indicatif.
    partial_credit_share: float = Field(ge=0, le=1)
    #: Note sur 20 sous laquelle la ligne est signalée au responsable (alerte, pas un refus).
    grade_alert_below: float = Field(ge=0, le=20)
    #: Lecture des PDF : nombre de pages accepté et taille des extraits envoyés au LLM.
    pdf_max_pages: int = Field(gt=0)
    llm_segment_max_chars: int = Field(gt=0)
    #: Délai d'un appel au LLM par le worker (remplace `llm_timeout_s`, réglé pour le chat).
    llm_timeout_s: float = Field(gt=0, allow_inf_nan=False)
    #: Modèle absent ou injoignable : délai avant de regarder à nouveau (secondes).
    model_wait_s: int = Field(gt=0)


class QcmReportSettings(BaseModel):
    """Rapport du test (SA-80) : niveaux, sur 100. **À valider par l'équipe pédagogique**."""

    solid_min: float = Field(gt=0, le=100)
    satisfactory_min: float = Field(gt=0, le=100)


class _YamlSource(PydanticBaseSettingsSource):
    """Source pydantic-settings qui lit `backend/config/app.yaml`."""

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        # Non utilisé : __call__ renvoie directement le dictionnaire complet.
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        data = load_yaml_config("app")
        return {
            key: value
            for key, value in data.items()
            if key in self.settings_cls.model_fields and key != "llm_api_key"
        }


class Settings(BaseSettings):
    """Réglages typés du backend."""

    model_config = SettingsConfigDict(
        # Le dernier fichier l'emporte : backend/.env surcharge le .env racine (SA-16).
        env_file=(REPO_DIR / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application ---
    app_env: AppEnv = "dev"
    app_name: str = "SmartCampus AI"
    app_version: str = "0.1.0"
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    log_level: str = "INFO"
    log_json: bool = True

    # --- LLM ---
    llm_probe_enabled: bool = False
    llm_base_url: HttpUrl | None = None
    llm_model: str | None = None
    llm_api_key: SecretStr | None = None
    llm_timeout_s: float = Field(default=20, gt=0, allow_inf_nan=False)

    # --- Base de données (secrets : uniquement par l'environnement) ---
    #: URL async de l'application, ex. postgresql+asyncpg://user:***@hote:5432/base
    database_url: str | None = None
    #: URL sync des migrations Alembic, ex. postgresql+psycopg://owner:***@hote:5432/base
    migration_database_url: str | None = None
    #: URL async lecture seule de l'outil RAG (rôle smartcampus_rag_reader, SA-16) ; E4.
    rag_reader_database_url: str | None = None
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_echo: bool = False
    db_ready_timeout_s: float = Field(default=2.0, gt=0)

    # --- Base vectorielle Chroma (décision du 2026-11-29 : remplace pgvector) ---
    #: Serveur Chroma (service Docker `chroma`). Il ne stocke que les vecteurs : le texte, les
    #: métadonnées et le filtre « citable » (publié, valide, indexé) restent dans PostgreSQL.
    chroma_url: str = "http://localhost:8001"
    #: Serveur Chroma jetable des tests (service `chroma-test`).
    chroma_test_url: str = "http://localhost:8002"
    #: Préfixe des collections (une collection par type de vecteur et par modèle d'embedding).
    chroma_collection_prefix: str = "smartcampus"
    chroma_timeout_s: float = Field(default=5.0, gt=0)

    # --- Stockage des fichiers (SA-42 ; décision du 2026-12-15 : MinIO par défaut) ---
    #: `minio` (défaut, service Docker `minio`) ou `local` (tests et secours, ADR-05).
    storage_backend: Literal["minio", "local"] = "minio"
    #: Dossier racine du stockage local (relatif : par rapport à `backend/`).
    storage_local_dir: str = "var/storage"
    #: Serveur MinIO (hôte:port, sans schéma) ; dans les conteneurs : `minio:9000`.
    minio_endpoint: str = "localhost:9000"
    #: Serveur MinIO jetable des tests (service `minio-test`).
    minio_test_endpoint: str = "localhost:9002"
    minio_bucket: str = "smartcampus-documents"
    minio_secure: bool = False
    #: Délai de connexion au serveur MinIO (secondes).
    minio_timeout_s: float = Field(default=3.0, gt=0)
    #: Identifiants MinIO : uniquement par l'environnement ou `.env` (jamais dans le code).
    minio_root_user: str | None = None
    minio_root_password: SecretStr | None = None

    # --- Worker d'indexation (SA-49, SA-14 §5.3) ---
    #: Sans modèle, les jobs d'indexation attendent en file.
    rag_components: Literal["none", "bge-m3"] = "none"
    bge_m3_onnx_dir: Path | None = None
    #: Attente entre deux passes quand la file est vide (secondes).
    worker_poll_interval_s: float = Field(default=2.0, gt=0)
    #: Bail d'un job pris par le worker (10 min, prolongé tant que le traitement avance).
    worker_lease_s: int = Field(default=600, gt=0)
    #: Base du délai de relance : run_after = now() + 2^attempts × base (30 s).
    worker_retry_base_s: int = Field(default=30, gt=0)

    # --- Équivalences (SA-70 à SA-72) : valeurs dans config/app.yaml ---
    equivalence: EquivalenceSettings
    qcm_report: QcmReportSettings

    # --- Authentification (SA-28, E3) : SA-5 §1.2, décision D3 ---
    #: Secret de signature HS256 des jetons d'accès (≥ 32 caractères, uniquement par l'env).
    #: Absent : connexion et inscription répondent 503, tout jeton Bearer est refusé.
    jwt_secret: SecretStr | None = None
    jwt_issuer: str = "smartcampus-ai"
    #: Jeton d'accès : 15 min (SA-5 §1.2).
    access_token_ttl_s: int = Field(default=900, gt=0)
    #: Jeton de renouvellement (cookie `sc_refresh`) : 7 jours, rotation à chaque usage.
    refresh_token_ttl_days: int = Field(default=7, gt=0)
    #: Cookies `Secure` ; None = automatique (désactivé en dev/test, actif ailleurs).
    cookie_secure: bool | None = None
    #: Anti-force brute de la connexion : 5 échecs / 15 min / IP + e-mail (SA-5).
    login_max_failures: int = Field(default=5, gt=0)
    login_window_s: int = Field(default=900, gt=0)
    #: Version de la politique de confidentialité inscrite dans le journal des consentements.
    consent_policy_version: str = "2026-11"
    #: Soumission d'une pré-inscription réservée aux comptes à e-mail vérifié (SA-5 :
    #: 403 ACCOUNT_NOT_VERIFIED). Désactivé tant que la vérification d'e-mail n'existe pas.
    preregistration_requires_verified_email: bool = False

    # --- Sessions visiteur et mémoire (SA-25, SA-26) : décision D-D ---
    visitor_idle_ttl_h: int = Field(default=24, gt=0)
    visitor_max_lifetime_days: int = Field(default=7, gt=0)
    #: Quota : 30 messages par fenêtre de 24 h.
    visitor_message_quota: int = Field(default=30, gt=0)
    visitor_quota_window_h: int = Field(default=24, gt=0)
    #: Purge des sessions expirées (et de leurs conversations) 30 jours après l'expiration.
    visitor_purge_after_days: int = Field(default=30, gt=0)
    #: Mémoire de travail transmise à l'agent : N derniers messages de la conversation.
    memory_context_messages: int = Field(default=20, gt=0)
    message_max_chars: int = Field(default=2000, gt=0)
    # --- Agent unique + scénarios guidés (ADR-07) ---
    #: Passages au plus dans la boucle agent ⇄ outils pour un même tour.
    agent_max_steps: int = Field(default=5, gt=0)
    #: Délai total de la boucle de l'agent pour un tour (SA-5 §3.4 : 45 s au total).
    agent_timeout_s: float = Field(default=45, gt=0, allow_inf_nan=False)
    # --- Sécurité des actions de l'agent (SA-63) ---
    #: Appels d'un même outil au plus dans un tour (un appel identique n'est jamais rejoué).
    #: 4 : les outils lisent une formation à la fois, il faut pouvoir en comparer plusieurs.
    agent_max_calls_per_tool: int = Field(default=4, gt=0)
    #: Tentatives d'écriture d'un même outil par utilisateur sur une heure glissante.
    agent_write_attempts_per_hour: int = Field(default=3, gt=0)
    #: Tours traités par le LLM pour un candidat connecté sur 24 h glissantes (les visiteurs
    #: ont déjà leur quota de messages).
    agent_candidate_turns_per_day: int = Field(default=60, gt=0)
    #: Validité d'une confirmation explicite avant l'écriture (secondes).
    agent_confirmation_ttl_s: int = Field(default=600, gt=0)
    # --- Réponses fondées sur les documents officiels (SA-55) ---
    #: Similarité cosinus minimale d'un passage pour être transmis au LLM et cité (0 à 1).
    #: Valeur provisoire, à calibrer avec les questions de test du RAG (SA-57, SA-58).
    rag_min_similarity: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    #: Formations recommandées au plus (SA-3 P2 : shortlist de 2 à 3 parcours).
    orientation_max_recommendations: int = Field(default=3, ge=1, le=5)
    #: Durée de validité d'une offre de rattachement (SA-29).
    attach_offer_ttl_min: int = Field(default=30, gt=0)

    @field_validator("jwt_secret", mode="before")
    @classmethod
    def _empty_jwt_secret(cls, value: object) -> object:
        """Variable vide (compose sans JWT_SECRET) = absente."""
        return None if value == "" else value

    @field_validator("minio_root_user", "minio_root_password", mode="before")
    @classmethod
    def _empty_minio_credentials(cls, value: object) -> object:
        """Variable vide (compose sans identifiant MinIO) = absente."""
        return None if value == "" else value

    @field_validator("llm_base_url", "llm_model", "llm_api_key", mode="before")
    @classmethod
    def _empty_llm_settings(cls, value: object) -> object:
        """Variable vide (compose sans LLM configuré) = absente : secours déterministe."""
        return None if value == "" else value

    @field_validator("jwt_secret")
    @classmethod
    def _check_jwt_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET doit contenir au moins 32 caractères.")
        return value

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cookies_secure(self) -> bool:
        """Attribut `Secure` des cookies (HTTPS) : actif hors dev/test sauf réglage explicite."""
        if self.cookie_secure is not None:
            return self.cookie_secure
        return self.app_env not in DEV_AUTH_ENVS

    @field_validator("database_url")
    @classmethod
    def _check_async_driver(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL doit utiliser le pilote async : postgresql+asyncpg://")
        return value

    @field_validator("migration_database_url")
    @classmethod
    def _check_sync_driver(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("postgresql+psycopg://"):
            raise ValueError(
                "MIGRATION_DATABASE_URL doit utiliser le pilote sync : postgresql+psycopg://"
            )
        return value

    @computed_field  # type: ignore[prop-decorator]
    @property
    def dev_auth_enabled(self) -> bool:
        """Vrai si l'authentification simulée (en-têtes X-Dev-*) est autorisée."""
        return self.app_env in DEV_AUTH_ENVS

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            _YamlSource(settings_cls),
            file_secret_settings,
        )


@lru_cache
def get_settings() -> Settings:
    """Réglages partagés (mis en cache). Les tests passent leurs propres `Settings`."""
    return Settings()
