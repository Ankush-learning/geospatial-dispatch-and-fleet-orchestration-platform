"""
Strict Pydantic v2 request and response schemas for the Geospatial Dispatch &
Fleet Orchestration Platform (IERS). Replaces all untyped dict payloads.
"""
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.auth import validate_password_policy


# ---------------------------------------------------------------------------
# Authentication & User Provisioning
# ---------------------------------------------------------------------------
class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class PublicRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    # Kept optional solely so elevated self-registration attempts can be rejected with 403
    role: Optional[str] = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Name must be at least 2 non-whitespace characters")
        return cleaned

    @field_validator("password")
    @classmethod
    def _check_password(cls, v: str) -> str:
        validate_password_policy(v)
        return v


class ProvisionUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    role: Literal["CITIZEN", "DISPATCHER", "HOSPITAL_STAFF", "AMBULANCE_OPERATOR"]
    assigned_entity_id: Optional[str] = Field(None, max_length=128)

    @field_validator("role", mode="before")
    @classmethod
    def _upper_role(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v

    @field_validator("password")
    @classmethod
    def _check_password(cls, v: str) -> str:
        validate_password_policy(v)
        return v

    @model_validator(mode="after")
    def _require_entity_for_operational_roles(self) -> "ProvisionUserRequest":
        if self.role in ("AMBULANCE_OPERATOR", "HOSPITAL_STAFF"):
            if not (self.assigned_entity_id and self.assigned_entity_id.strip()):
                raise ValueError(
                    f"assigned_entity_id is required when provisioning role '{self.role}'"
                )
        return self


# ---------------------------------------------------------------------------
# Public-safe & Role-scoped Resource Schemas
# ---------------------------------------------------------------------------
class PublicHospitalSummary(BaseModel):
    """Public-safe hospital directory entry (no internal operational notes or staff contacts)."""
    id: str
    hospital_code: Optional[str] = None
    name: str
    city: Optional[str] = None
    latitude: float
    longitude: float
    trauma_level: Optional[int] = None
    has_helipad: Optional[bool] = None
    has_icu: Optional[bool] = None
    has_trauma_care: Optional[bool] = None
    has_cardiology: Optional[bool] = None
    service_status: Optional[str] = "OPERATIONAL"


class AmbulanceStatusUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "AVAILABLE",
        "ASSIGNED",
        "EN_ROUTE_TO_EMERGENCY",
        "ARRIVED_AT_EMERGENCY",
        "PICKUP_IN_PROGRESS",
        "PATIENT_PICKED_UP",
        "PATIENT_ONBOARD",
        "EN_ROUTE_TO_HOSPITAL",
        "ARRIVED_AT_HOSPITAL",
        "HANDOVER_IN_PROGRESS",
        "PENDING_VERIFICATION",
        "OFF_DUTY",
        "MAINTENANCE",
    ]

    @field_validator("status", mode="before")
    @classmethod
    def _upper_status(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v


# ---------------------------------------------------------------------------
# Emergencies & Workflow
# ---------------------------------------------------------------------------
class IncidentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latitude: float = Field(15.3647, ge=-90.0, le=90.0)
    longitude: float = Field(75.1240, ge=-180.0, le=180.0)
    incident_type: str = Field("Acute Cardiac Arrest", min_length=2, max_length=120)
    description: str = Field("", max_length=2000)
    people_affected: int = Field(1, ge=1, le=500)
    caller_name: Optional[str] = Field(None, max_length=120)
    caller_phone: str = Field("112", min_length=3, max_length=32)
    location_source: str = Field("CITIZEN_PORTAL", max_length=64)
    priority: Optional[Literal["P1", "P2", "P3", "P4"]] = None
    auto_assign: bool = True

    @field_validator("priority", mode="before")
    @classmethod
    def _upper_prio(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v.strip().upper() if isinstance(v, str) else v


class IncidentStatusUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "RECEIVED",
        "REPORTED",
        "ASSIGNED",
        "EN_ROUTE_TO_EMERGENCY",
        "ARRIVED_AT_EMERGENCY",
        "PICKUP_IN_PROGRESS",
        "PATIENT_PICKED_UP",
        "PATIENT_ONBOARD",
        "EN_ROUTE_TO_HOSPITAL",
        "ARRIVED_AT_HOSPITAL",
        "HANDOVER_IN_PROGRESS",
        "PENDING_VERIFICATION",
        "COMPLETED",
        "CANCELLED",
    ]
    remarks: Optional[str] = Field(None, max_length=500)

    @field_validator("status", mode="before")
    @classmethod
    def _upper_status(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v


class WorkflowAssignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ambulance_id: str = Field(..., min_length=1, max_length=128)
    hospital_id: str = Field(..., min_length=1, max_length=128)
    override_reason: str = Field("", max_length=500)


class CrewActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "ACCEPT_AND_START",
        "ARRIVED_AT_EMERGENCY",
        "PATIENT_PICKED_UP",
        "START_HOSPITAL_JOURNEY",
        "ARRIVED_AT_HOSPITAL",
        "SUBMIT_COMPLETION",
    ]

    @field_validator("action", mode="before")
    @classmethod
    def _upper_action(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v


class VerifyCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["APPROVE", "REJECT"] = "APPROVE"
    notes: str = Field("", max_length=500)

    @field_validator("decision", mode="before")
    @classmethod
    def _upper_decision(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v


# ---------------------------------------------------------------------------
# Routing, Traffic & Simulation
# ---------------------------------------------------------------------------
class RoutingCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_lat: float = Field(..., ge=-90.0, le=90.0)
    start_lon: float = Field(..., ge=-180.0, le=180.0)
    end_lat: float = Field(..., ge=-90.0, le=90.0)
    end_lon: float = Field(..., ge=-180.0, le=180.0)
    algorithm: Literal["DIJKSTRA", "ASTAR"] = "DIJKSTRA"
    vehicle_height: float = Field(2.4, gt=0.0, le=10.0)
    vehicle_width: float = Field(2.2, gt=0.0, le=6.0)
    vehicle_weight: float = Field(3.5, gt=0.0, le=100.0)
    strict_clearance: bool = False

    @field_validator("algorithm", mode="before")
    @classmethod
    def _upper_algo(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v


class TrafficSimulateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: Literal["FREE_FLOW", "MODERATE", "RUSH_HOUR", "SEVERE"] = "MODERATE"

    @field_validator("level", mode="before")
    @classmethod
    def _upper_level(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v


class CorridorToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: bool = True


class RoadClosureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    road_id: int = Field(..., gt=0)
    is_blocked: bool = True


class SimulationStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_concurrent: int = Field(4, ge=1, le=8)
    spawn_interval_s: int = Field(6, ge=3, le=60)
    speed_multiplier: float = Field(2.0, ge=1.0, le=10.0)


class SimulationConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    speed_multiplier: Optional[float] = Field(None, ge=1.0, le=10.0)
    max_concurrent: Optional[int] = Field(None, ge=1, le=8)
    spawn_interval_s: Optional[int] = Field(None, ge=3, le=60)


# ---------------------------------------------------------------------------
# Complaints & Hospital Staff Portal
# ---------------------------------------------------------------------------
class ComplaintCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_id: Optional[str] = Field(None, max_length=128)
    category: str = Field("RESPONSE_DELAY", min_length=2, max_length=64)
    description: str = Field(..., min_length=3, max_length=2000)


class ComplaintResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["OPEN", "IN_REVIEW", "RESOLVED"] = "RESOLVED"
    dispatcher_response: str = Field("Resolved", max_length=1000)

    @field_validator("status", mode="before")
    @classmethod
    def _upper_status(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v


class HospitalFacilityUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_beds: int = Field(..., ge=0, le=10000)
    icu_available: int = Field(..., ge=0, le=5000)
    trauma_beds_available: int = Field(0, ge=0, le=5000)
    emergency_dept_capacity: int = Field(0, ge=0, le=5000)
    service_status: Literal["OPERATIONAL", "LIMITED", "DIVERTING", "MAINTENANCE"] = "OPERATIONAL"
    service_notes: str = Field("", max_length=500)

    @field_validator("service_status", mode="before")
    @classmethod
    def _upper_status(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v

    @model_validator(mode="after")
    def _check_bed_bounds(self) -> "HospitalFacilityUpdateRequest":
        if self.icu_available > self.total_beds:
            raise ValueError("icu_available cannot exceed total_beds")
        if self.trauma_beds_available > self.total_beds:
            raise ValueError("trauma_beds_available cannot exceed total_beds")
        return self


class HospitalCsvPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    csv_text: str = Field(..., min_length=1)
    mapping: Optional[Dict[str, str]] = None


class HospitalCsvCommitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    csv_text: str = Field(..., min_length=1)
    filename: str = Field("upload.csv", min_length=1, max_length=255)
    import_mode: Literal["UPDATE_EXISTING", "INSERT_NEW"] = "UPDATE_EXISTING"
    mapping: Optional[Dict[str, str]] = None

    @field_validator("import_mode", mode="before")
    @classmethod
    def _upper_mode(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v
