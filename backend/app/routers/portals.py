"""
Role-Scoped Stakeholder Portal Routers — Canonical emergency_db (schema: public)
"""
from typing import Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text

from app.core.database import get_db
from app.core.auth import require_roles, hash_password
from app.schemas import (
    HospitalCsvCommitRequest,
    HospitalCsvPreviewRequest,
    HospitalFacilityUpdateRequest,
    ProvisionUserRequest,
)
from app.services.pgrouting_service import compute_pgrouting_path
from app.services.csv_import_service import get_sample_csv, parse_and_validate_csv, execute_hospital_csv_import

router = APIRouter(prefix="/api/v1", tags=["Stakeholder Portals"])


# ============================================================================
# 1. CITIZEN PORTAL (public.emergencies)
# ============================================================================
@router.get("/citizen/my-reports")
async def citizen_my_reports(
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("CITIZEN")),
):
    res = await db.execute(
        text("""
            SELECT e.emergency_id::text AS id, e.incident_code, e.incident_type, e.severity AS priority,
                   e.status, e.people_affected, e.description, e.latitude, e.longitude,
                   e.created_at AS reported_at, e.eta_seconds,
                   a.call_sign AS ambulance_callsign, a.status AS ambulance_status,
                   h.name AS hospital_name
            FROM public.emergencies e
            LEFT JOIN public.ambulances a ON a.ambulance_id = e.assigned_ambulance_id
            LEFT JOIN public.hospitals h ON h.hospital_id = e.target_hospital_id
            WHERE e.reported_by_email = :email
            ORDER BY e.created_at DESC
        """),
        {"email": user["email"]},
    )
    return [dict(r) for r in res.mappings().all()]


@router.get("/citizen/track/{incident_id}")
async def citizen_track_emergency(
    incident_id: str,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("CITIZEN")),
):
    inc = (await db.execute(
        text("""
            SELECT e.emergency_id::text AS id, e.incident_code, e.incident_type, e.severity AS priority,
                   e.status, e.latitude, e.longitude, e.nearest_node_id, e.eta_seconds,
                   a.call_sign AS ambulance_callsign, a.status AS ambulance_status,
                   a.latitude AS amb_lat, a.longitude AS amb_lon, a.current_node_id AS amb_node,
                   h.name AS hospital_name, h.latitude AS hosp_lat, h.longitude AS hosp_lon
            FROM public.emergencies e
            LEFT JOIN public.ambulances a ON a.ambulance_id = e.assigned_ambulance_id
            LEFT JOIN public.hospitals h ON h.hospital_id = e.target_hospital_id
            WHERE e.emergency_id::text = :iid AND e.reported_by_email = :email
        """),
        {"iid": incident_id, "email": user["email"]},
    )).mappings().first()
    if not inc:
        raise HTTPException(status_code=404, detail="Emergency report not found for your account")

    route = None
    if inc["amb_node"] and inc["nearest_node_id"] and inc["status"] not in ("COMPLETED", "CANCELLED"):
        route = await compute_pgrouting_path(
            db, int(inc["amb_node"]), int(inc["nearest_node_id"]), algorithm="ASTAR", vehicle_mode="AMBULANCE"
        )

    events = (await db.execute(
        text(
            "SELECT new_status, remarks, created_at "
            "FROM public.emergency_events WHERE emergency_id = CAST(:iid AS uuid) ORDER BY created_at DESC"
        ),
        {"iid": incident_id},
    )).mappings().all()

    return {"incident": dict(inc), "live_route": route, "timeline": [dict(e) for e in events]}


# ============================================================================
# 2. HOSPITAL STAFF PORTAL (public.hospitals, public.hospital_capacity_history, public.hospital_csv_imports)
# ============================================================================
def _staff_hid(user: Dict[str, Any]) -> str:
    hid = user.get("assigned_entity_id")
    if not hid:
        raise HTTPException(status_code=403, detail="No hospital_id associated with this account")
    return hid


@router.get("/hospital/my-facility")
async def hospital_my_facility(
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("HOSPITAL_STAFF")),
):
    hid = _staff_hid(user)
    row = (await db.execute(
        text("""
            SELECT hospital_id::text AS id, hospital_code, name, latitude, longitude, city,
                   available_beds, total_beds, icu_available, trauma_beds_available,
                   emergency_dept_capacity, trauma_level, has_helipad, has_icu,
                   has_trauma_care, has_cardiology, contact_number,
                   service_status, service_notes, attributes_simulated
            FROM public.hospitals WHERE hospital_id = CAST(:hid AS uuid)
        """),
        {"hid": hid},
    )).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Assigned hospital not found")
    return dict(row)


@router.patch("/hospital/my-facility")
async def hospital_update_my_facility(
    payload: HospitalFacilityUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("HOSPITAL_STAFF")),
):
    hid = _staff_hid(user)
    svc_notes = payload.service_notes.strip()

    await db.execute(
        text("""
            UPDATE public.hospitals
            SET available_beds = :tb, total_beds = :tb, icu_available = :icu,
                trauma_beds_available = :trb, emergency_dept_capacity = :edc,
                service_status = :sst, service_notes = :snt
            WHERE hospital_id = CAST(:hid AS uuid)
        """),
        {
            "tb": payload.total_beds,
            "icu": payload.icu_available,
            "trb": payload.trauma_beds_available,
            "edc": payload.emergency_dept_capacity,
            "sst": payload.service_status,
            "snt": svc_notes,
            "hid": hid,
        },
    )
    await db.execute(
        text("""
            INSERT INTO public.hospital_capacity_history (
                hospital_id, changed_by, total_beds, icu_available,
                trauma_beds_available, emergency_dept_capacity, service_status, remarks
            ) VALUES (CAST(:hid AS uuid), :cb, :tb, :icu, :trb, :edc, :sst, :rem)
        """),
        {
            "hid": hid,
            "cb": user["email"],
            "tb": payload.total_beds,
            "icu": payload.icu_available,
            "trb": payload.trauma_beds_available,
            "edc": payload.emergency_dept_capacity,
            "sst": payload.service_status,
            "rem": svc_notes or "Manual capacity update",
        },
    )
    await db.commit()
    return await hospital_my_facility(db, user)


@router.get("/hospital/incoming")
async def hospital_incoming(
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("HOSPITAL_STAFF")),
):
    hid = _staff_hid(user)
    res = await db.execute(
        text("""
            SELECT e.emergency_id::text AS id, e.incident_type, e.severity AS priority, e.status,
                   e.people_affected, e.eta_seconds, a.call_sign, a.status AS ambulance_status
            FROM public.emergencies e
            LEFT JOIN public.ambulances a ON a.ambulance_id = e.assigned_ambulance_id
            WHERE e.target_hospital_id = CAST(:hid AS uuid) AND e.status NOT IN ('COMPLETED', 'CANCELLED')
            ORDER BY e.created_at DESC
        """),
        {"hid": hid},
    )
    return [dict(r) for r in res.mappings().all()]


@router.get("/hospital/capacity-history")
async def hospital_capacity_history(
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("HOSPITAL_STAFF")),
):
    hid = _staff_hid(user)
    res = await db.execute(
        text("""
            SELECT history_id, changed_by, total_beds, icu_available, trauma_beds_available,
                   emergency_dept_capacity, service_status, remarks, created_at
            FROM public.hospital_capacity_history
            WHERE hospital_id = CAST(:hid AS uuid)
            ORDER BY created_at DESC LIMIT 50
        """),
        {"hid": hid},
    )
    return [dict(r) for r in res.mappings().all()]


@router.get("/hospital/csv/template")
async def hospital_csv_template(user: Dict[str, Any] = Depends(require_roles("HOSPITAL_STAFF"))):
    hid = _staff_hid(user)
    return Response(
        content=get_sample_csv(hid),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=iers_hospital_template.csv"},
    )


@router.post("/hospital/csv/preview")
async def hospital_csv_preview(
    payload: HospitalCsvPreviewRequest,
    user: Dict[str, Any] = Depends(require_roles("HOSPITAL_STAFF")),
):
    hid = _staff_hid(user)
    try:
        return parse_and_validate_csv(payload.csv_text, hid, payload.mapping)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/hospital/csv/commit")
async def hospital_csv_commit(
    payload: HospitalCsvCommitRequest,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("HOSPITAL_STAFF")),
):
    hid = _staff_hid(user)
    try:
        return await execute_hospital_csv_import(
            db,
            payload.csv_text,
            payload.filename,
            hid,
            user["email"],
            payload.import_mode,
            payload.mapping,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/hospital/csv/history")
async def hospital_csv_history(
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("HOSPITAL_STAFF")),
):
    hid = _staff_hid(user)
    res = await db.execute(
        text("""
            SELECT import_id, original_filename, uploaded_by, import_mode,
                   total_rows, successful_rows, failed_rows, status, created_at
            FROM public.hospital_csv_imports
            WHERE hospital_id = CAST(:hid AS uuid)
            ORDER BY created_at DESC LIMIT 30
        """),
        {"hid": hid},
    )
    return [dict(r) for r in res.mappings().all()]


# ============================================================================
# 3. AMBULANCE OPERATOR PORTAL (public.ambulances, public.emergencies)
# ============================================================================
def _op_aid(user: Dict[str, Any]) -> str:
    aid = user.get("assigned_entity_id")
    if not aid:
        raise HTTPException(status_code=403, detail="No ambulance_id associated with this account")
    return aid


@router.get("/operator/my-unit")
async def operator_my_unit(
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("AMBULANCE_OPERATOR")),
):
    aid = _op_aid(user)
    unit = (await db.execute(
        text("""
            SELECT ambulance_id::text AS id, ambulance_code, call_sign, registration_number,
                   vehicle_type, status, latitude, longitude, current_node_id,
                   height_meters, width_meters, weight_tons, driver_name, capabilities
            FROM public.ambulances WHERE ambulance_id = CAST(:aid AS uuid)
        """),
        {"aid": aid},
    )).mappings().first()
    if not unit:
        raise HTTPException(status_code=404, detail="Assigned ambulance unit not found")
    active_inc = (await db.execute(
        text("""
            SELECT e.emergency_id::text AS id, e.incident_code, e.incident_type, e.severity AS priority,
                   e.status, e.latitude, e.longitude, e.description, e.eta_seconds,
                   e.remaining_distance_m, e.active_leg, e.active_route_json,
                   h.name AS hospital_name, h.latitude AS hosp_lat, h.longitude AS hosp_lon
            FROM public.emergencies e
            LEFT JOIN public.hospitals h ON h.hospital_id = e.target_hospital_id
            WHERE e.assigned_ambulance_id = CAST(:aid AS uuid) AND e.status NOT IN ('COMPLETED', 'CANCELLED')
            ORDER BY e.created_at DESC LIMIT 1
        """),
        {"aid": aid},
    )).mappings().first()
    return {"unit": dict(unit), "active_assignment": dict(active_inc) if active_inc else None, "allowed_next_states": []}


@router.get("/operator/history")
async def operator_history(
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(require_roles("AMBULANCE_OPERATOR")),
):
    aid = _op_aid(user)
    res = await db.execute(
        text("""
            SELECT e.emergency_id::text AS id, e.incident_type, e.severity AS priority, e.status,
                   e.created_at AS reported_at, h.name AS hospital_name
            FROM public.emergencies e
            LEFT JOIN public.hospitals h ON h.hospital_id = e.target_hospital_id
            WHERE e.assigned_ambulance_id = CAST(:aid AS uuid)
            ORDER BY e.created_at DESC LIMIT 30
        """),
        {"aid": aid},
    )
    return [dict(r) for r in res.mappings().all()]


# ============================================================================
# 4. DISPATCHER GIS BBOX & STORAGE ARCHITECTURE (emergency_db.public)
# ============================================================================
@router.get("/gis/roads-bbox")
async def get_roads_by_bbox(
    min_lon: float = Query(..., ge=-180.0, le=180.0),
    min_lat: float = Query(..., ge=-90.0, le=90.0),
    max_lon: float = Query(..., ge=-180.0, le=180.0),
    max_lat: float = Query(..., ge=-90.0, le=90.0),
    zoom: int = Query(12, ge=1, le=22),
    db: AsyncSession = Depends(get_db),
):
    """3-Tier multi-scale PostGIS road query with display-only ST_SimplifyPreserveTopology (routing graph untouched)."""
    if min_lon >= max_lon or min_lat >= max_lat:
        raise HTTPException(status_code=422, detail="Invalid bounding box: min must be strictly less than max")

    if zoom <= 10:
        hw_filter = "highway IN ('trunk', 'trunk_link', 'primary', 'primary_link')"
        tol = 0.001
    elif zoom <= 13:
        hw_filter = "highway IN ('trunk', 'trunk_link', 'primary', 'primary_link', 'secondary', 'secondary_link', 'tertiary')"
        tol = 0.0002
    else:
        hw_filter = "highway IS NOT NULL"
        tol = 0.00002

    res = await db.execute(
        text(f"""
            SELECT road_id, name, highway, is_oneway, is_blocked, is_emergency_corridor, traffic_multiplier,
                   ST_AsGeoJSON(ST_SimplifyPreserveTopology(geom, :tol))::json AS geometry
            FROM public.roads
            WHERE geom && ST_MakeEnvelope(:min_lon, :min_lat, :max_lon, :max_lat, 4326) AND {hw_filter}
            LIMIT 1500
        """),
        {"min_lon": min_lon, "min_lat": min_lat, "max_lon": max_lon, "max_lat": max_lat, "tol": tol},
    )
    features = [
        {
            "type": "Feature",
            "geometry": r["geometry"],
            "properties": {
                "road_id": r["road_id"],
                "name": r["name"] or f"{r['highway']} road",
                "highway": r["highway"],
                "is_oneway": bool(r["is_oneway"]),
                "is_blocked": bool(r["is_blocked"]),
                "is_emergency_corridor": bool(r["is_emergency_corridor"]),
                "traffic_multiplier": float(r["traffic_multiplier"] or 1.0),
            },
        }
        for r in res.mappings().all()
    ]
    return {"type": "FeatureCollection", "zoom": zoom, "count": len(features), "features": features}


@router.get("/gis/network-diagnostics")
async def get_gis_network_diagnostics(
    db: AsyncSession = Depends(get_db),
    _: Dict[str, Any] = Depends(require_roles("DISPATCHER")),
):
    """Real PostGIS + pgRouting connectivity & topology diagnostics for Hubballi-Dharwad."""
    row = (await db.execute(text("""
        SELECT
            (SELECT count(*) FROM public.roads) AS total_road_segments,
            (SELECT count(*) FROM public.road_nodes) AS total_graph_vertices,
            (SELECT count(*) FROM public.road_nodes WHERE in_giant_component) AS giant_component_vertices,
            (SELECT count(*) FROM public.road_nodes WHERE NOT in_giant_component) AS isolated_vertices,
            (SELECT count(*) FROM public.roads WHERE NOT ST_IsValid(geom)) AS invalid_geometries,
            (SELECT count(*) FROM public.hospitals) AS total_hospitals,
            (SELECT count(*) FROM public.hospitals h JOIN public.road_nodes n ON n.node_id = h.nearest_node_id::bigint WHERE n.in_giant_component) AS connected_hospitals,
            (SELECT count(*) FROM public.ambulances) AS total_ambulances,
            (SELECT count(*) FROM public.ambulances WHERE is_simulated) AS simulated_ambulances
    """))).mappings().first()
    d = {k: int(v or 0) for k, v in dict(row).items()}
    d["unconnected_hospitals"] = d["total_hospitals"] - d["connected_hospitals"]
    return d


@router.get("/system/storage-architecture")
async def get_storage_architecture(
    db: AsyncSession = Depends(get_db),
    _: Dict[str, Any] = Depends(require_roles("DISPATCHER")),
):
    tables = [
        ("roads", "Hubballi-Dharwad Road Network + Traffic Weights", "geom (LineString, 4326)", "Persistent GIS"),
        ("road_nodes", "Routing Graph Vertices", "location (Point, 4326)", "Persistent GIS"),
        ("hospitals", "Real OSM Hospital Coords + Capacity", "location (Point, 4326)", "Persistent"),
        ("ambulances", "Fleet Units, Status & Live Location", "current_location (Point, 4326)", "Persistent"),
        ("emergencies", "Citizen & Dispatcher Emergency Records", "location (Point, 4326)", "Persistent"),
        ("dispatches", "Transactional Ambulance Dispatch Assignments", "None", "Persistent"),
        ("emergency_events", "Emergency Status Transition Audit Log", "None", "Persistent"),
        ("route_history", "pgRouting Dijkstra / A* Calculated Routes", "route_geom (Geometry, 4326)", "Persistent"),
        ("hospital_capacity_history", "Hospital Staff Bed Update Audit", "None", "Persistent"),
        ("hospital_csv_imports", "Hospital Bulk CSV Import Audit", "None", "Persistent"),
        ("ambulance_location_history", "GPS / Simulated Telemetry Trail", "geom (Point, 4326)", "Persistent / Simulated"),
        ("complaints", "Citizen Complaints & Dispatcher Resolution", "None", "Persistent"),
        ("users", "Authenticated Stakeholder Accounts", "None", "Persistent"),
    ]
    inv = []
    for tname, purpose, scol, cat in tables:
        cnt = (await db.execute(text(f"SELECT count(*) FROM public.{tname}"))).scalar()
        inv.append({"table": f"public.{tname}", "purpose": purpose, "spatial_column": scol, "category": cat, "row_count": int(cnt or 0)})
    return {"database": "emergency_db (PostgreSQL + PostGIS + pgRouting)", "schema": "public", "inventory": inv}


# ============================================================================
# 5. USER & OPERATOR ACCESS PROVISIONING (Dispatcher-Authorized)
# ============================================================================
@router.post("/users", status_code=201)
async def create_stakeholder_user(
    payload: ProvisionUserRequest,
    db: AsyncSession = Depends(get_db),
    _: Dict[str, Any] = Depends(require_roles("DISPATCHER")),
):
    """
    Dispatcher-authorized provisioning of CITIZEN, DISPATCHER, HOSPITAL_STAFF, or AMBULANCE_OPERATOR accounts.
    Requires explicit assigned_entity_id (UUID or code) for AMBULANCE_OPERATOR and HOSPITAL_STAFF.
    """
    name = payload.name.strip()
    email = payload.email.strip().lower()
    role = payload.role
    entity_ref = (payload.assigned_entity_id or "").strip() or None

    resolved_entity_id = None
    if role == "AMBULANCE_OPERATOR":
        row = (await db.execute(
            text(
                "SELECT ambulance_id::text FROM public.ambulances "
                "WHERE ambulance_id::text = :ref OR ambulance_code = :ref LIMIT 1"
            ),
            {"ref": entity_ref},
        )).first()
        if not row:
            raise HTTPException(status_code=404, detail=f"Ambulance '{entity_ref}' not found")
        resolved_entity_id = row[0]
    elif role == "HOSPITAL_STAFF":
        row = (await db.execute(
            text(
                "SELECT hospital_id::text FROM public.hospitals "
                "WHERE hospital_id::text = :ref OR hospital_code = :ref LIMIT 1"
            ),
            {"ref": entity_ref},
        )).first()
        if not row:
            raise HTTPException(status_code=404, detail=f"Hospital '{entity_ref}' not found")
        resolved_entity_id = row[0]

    res = await db.execute(
        text("""
            INSERT INTO public.users (name, email, password_hash, role, assigned_entity_id, is_active)
            VALUES (:name, :email, :pwh, :role, :eid, TRUE)
            ON CONFLICT (email) DO UPDATE
            SET name = EXCLUDED.name,
                password_hash = EXCLUDED.password_hash,
                role = EXCLUDED.role,
                assigned_entity_id = EXCLUDED.assigned_entity_id,
                is_active = TRUE
            RETURNING user_id::text, name, email, role, assigned_entity_id
        """),
        {"name": name, "email": email, "pwh": hash_password(payload.password), "role": role, "eid": resolved_entity_id},
    )
    await db.commit()
    return dict(res.mappings().first())
