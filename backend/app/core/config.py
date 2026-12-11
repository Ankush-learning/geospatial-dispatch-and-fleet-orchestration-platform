import os
from typing import List
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_database_url() -> str:
    """
    Build the canonical PostgreSQL + PostGIS + pgRouting connection URL from environment variables.
    No personal or production credentials are hardcoded in source control.
    """
    if env_url := os.getenv("DATABASE_URL"):
        return env_url

    user = os.getenv("POSTGRES_USER", "iers_user")
    password = os.getenv("POSTGRES_PASSWORD", "")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5434")
    db = os.getenv("POSTGRES_DB", "emergency_db")
    auth = f"{user}:{password}@" if password else f"{user}@"
    return f"postgresql+asyncpg://{auth}{host}:{port}/{db}"


class Settings(BaseSettings):
    APP_NAME: str = "Geospatial Dispatch & Fleet Orchestration Platform (IERS)"
    API_V1_PREFIX: str = "/api/v1"
    ENVIRONMENT: str = "development"  # development | staging | production
    DEBUG: bool = False

    # Canonical PostgreSQL + PostGIS + pgRouting deployment (schema: public)
    DATABASE_URL: str = _default_database_url()
    DB_SCHEMA: str = "public"

    # Security & Auth
    IERS_JWT_SECRET: str = ""
    JWT_TTL_SECONDS: int = 60 * 60 * 12  # 12 hours
    JWT_ISSUER: str = "iers-geospatial-dispatch"
    MIN_PASSWORD_LENGTH: int = 8

    # Explicit CORS origins (comma-separated in .env or JSON list)
    CORS_ALLOWED_ORIGINS: List[str] = [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    # Routing & Snapping Safeguards
    MAX_SNAP_DISTANCE_INCIDENT_M: float = 150.0
    MAX_SNAP_DISTANCE_AMBULANCE_M: float = 200.0
    MAX_SNAP_DISTANCE_HOSPITAL_M: float = 300.0
    MAX_SNAP_DISTANCE_DEFAULT_M: float = 250.0

    # Projected metric SRID for Hubballi-Dharwad (~75.1E -> WGS 84 / UTM zone 43N)
    ASTAR_PROJECTED_SRID: int = 32643
    # Defensible upper-bound road speed (km/h) for admissible A* Euclidean heuristic
    ASTAR_MAX_SPEED_KMH: float = 120.0
    # Simulated emergency corridor travel-time multiplier (40% reduction)
    EMERGENCY_CORRIDOR_FACTOR: float = 0.6
    # Simulated contraflow traversal safety penalty multiplier
    CONTRAFLOW_PENALTY_FACTOR: float = 1.35

    # Map & Simulation
    SIMULATION_TICK_SECONDS: float = 1.0
    DEFAULT_SPEED_LIMIT_KMH: float = 50.0
    CONGESTION_PENALTY_FACTOR: float = 2.5

    @field_validator("CORS_ALLOWED_ORIGINS", mode="before")
    @classmethod
    def _parse_cors_origins(cls, v):
        if isinstance(v, str):
            origins = [item.strip() for item in v.split(",") if item.strip()]
            if "*" in origins:
                raise ValueError("Wildcard '*' origin is not permitted when credentials are enabled")
            return origins
        if isinstance(v, list) and "*" in v:
            raise ValueError("Wildcard '*' origin is not permitted when credentials are enabled")
        return v

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="allow",
    )


settings = Settings()
