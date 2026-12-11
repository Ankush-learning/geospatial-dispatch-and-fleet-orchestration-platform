-- ============================================================================
-- Migration 015: Routing Correctness, OSM Clearance Provenance,
--                Geography KNN Index, and Concurrency Integrity
-- Canonical Database: emergency_db (schema: public)
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS hstore;
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pgrouting;

-- 1. Geography GiST index on public.road_nodes to support metric KNN (<->)
CREATE INDEX IF NOT EXISTS idx_road_nodes_geography
    ON public.road_nodes USING GIST ((location::geography));

-- 2. Provenance & verification columns for physical road clearances and policy
ALTER TABLE public.roads
    ADD COLUMN IF NOT EXISTS height_restriction_source TEXT DEFAULT 'UNKNOWN',
    ADD COLUMN IF NOT EXISTS width_restriction_source TEXT DEFAULT 'UNKNOWN',
    ADD COLUMN IF NOT EXISTS weight_restriction_source TEXT DEFAULT 'UNKNOWN',
    ADD COLUMN IF NOT EXISTS contraflow_policy_source TEXT DEFAULT 'SIMULATED_POLICY';

-- 3. Safe OSM restriction parsers (handles metres, feet/inches, tonnes, and special strings)
CREATE OR REPLACE FUNCTION public.parse_osm_length_m(raw_val TEXT)
RETURNS DOUBLE PRECISION
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    cleaned TEXT;
    feet_part DOUBLE PRECISION;
    inch_part DOUBLE PRECISION;
    m_match TEXT[];
BEGIN
    IF raw_val IS NULL THEN
        RETURN NULL;
    END IF;
    cleaned := lower(btrim(raw_val));
    IF cleaned IN ('', 'default', 'none', 'unsigned', 'below_default', 'no', 'unknown') THEN
        RETURN NULL;
    END IF;

    -- Feet and inches format, e.g. 12'6" or 12' 6"
    m_match := regexp_match(cleaned, '^([0-9]+(?:\.[0-9]+)?)\s*''\s*([0-9]+(?:\.[0-9]+)?)?\s*"?$');
    IF m_match IS NOT NULL THEN
        feet_part := m_match[1]::DOUBLE PRECISION;
        inch_part := COALESCE(NULLIF(m_match[2], '')::DOUBLE PRECISION, 0.0);
        RETURN ROUND(((feet_part * 0.3048) + (inch_part * 0.0254))::NUMERIC, 3)::DOUBLE PRECISION;
    END IF;

    -- Feet suffix, e.g. 14ft or 14 ft
    m_match := regexp_match(cleaned, '^([0-9]+(?:\.[0-9]+)?)\s*(?:ft|feet)$');
    IF m_match IS NOT NULL THEN
        RETURN ROUND((m_match[1]::DOUBLE PRECISION * 0.3048)::NUMERIC, 3)::DOUBLE PRECISION;
    END IF;

    -- Metric meters, e.g. 4.2, 4.2m, 4.2 m
    m_match := regexp_match(cleaned, '^([0-9]+(?:\.[0-9]+)?)\s*(?:m|meter|meters|metre|metres)?$');
    IF m_match IS NOT NULL THEN
        IF m_match[1]::DOUBLE PRECISION > 0 AND m_match[1]::DOUBLE PRECISION <= 50.0 THEN
            RETURN m_match[1]::DOUBLE PRECISION;
        END IF;
    END IF;

    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION public.parse_osm_weight_t(raw_val TEXT)
RETURNS DOUBLE PRECISION
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    cleaned TEXT;
    m_match TEXT[];
BEGIN
    IF raw_val IS NULL THEN
        RETURN NULL;
    END IF;
    cleaned := lower(btrim(raw_val));
    IF cleaned IN ('', 'default', 'none', 'unsigned', 'no', 'unknown') THEN
        RETURN NULL;
    END IF;

    -- Kilograms, e.g. 3500kg
    m_match := regexp_match(cleaned, '^([0-9]+(?:\.[0-9]+)?)\s*(?:kg|kilograms?)$');
    IF m_match IS NOT NULL THEN
        RETURN ROUND((m_match[1]::DOUBLE PRECISION / 1000.0)::NUMERIC, 3)::DOUBLE PRECISION;
    END IF;

    -- Metric tonnes, e.g. 7.5, 7.5t, 7.5 tons
    m_match := regexp_match(cleaned, '^([0-9]+(?:\.[0-9]+)?)\s*(?:t|tons?|tonnes?)?$');
    IF m_match IS NOT NULL THEN
        IF m_match[1]::DOUBLE PRECISION > 0 AND m_match[1]::DOUBLE PRECISION <= 200.0 THEN
            RETURN m_match[1]::DOUBLE PRECISION;
        END IF;
    END IF;

    RETURN NULL;
END;
$$;

-- 4. Populate OSM-verified physical clearances where tags exist; distinguish ASSUMED vs OSM_TAG vs UNKNOWN
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'roads' AND column_name = 'other_tags'
    ) THEN
        -- Populate max_height_m from OSM maxheight / maxheight:physical tags
        UPDATE public.roads
        SET max_height_m = parsed_h,
            height_restriction_source = 'OSM_TAG'
        FROM (
            SELECT road_id,
                   COALESCE(
                       public.parse_osm_length_m((other_tags::hstore)->'maxheight:physical'),
                       public.parse_osm_length_m((other_tags::hstore)->'maxheight')
                   ) AS parsed_h
            FROM public.roads
            WHERE other_tags IS NOT NULL
        ) sub
        WHERE public.roads.road_id = sub.road_id
          AND sub.parsed_h IS NOT NULL;

        -- Mark untagged height rows explicitly as CLASS_DEFAULT (not verified OSM)
        UPDATE public.roads
        SET height_restriction_source = 'CLASS_DEFAULT'
        WHERE height_restriction_source = 'UNKNOWN'
          AND max_height_m IS NOT NULL;

        -- Populate max_width_m from OSM maxwidth / width tags
        UPDATE public.roads
        SET max_width_m = parsed_w,
            width_restriction_source = 'OSM_TAG'
        FROM (
            SELECT road_id,
                   COALESCE(
                       public.parse_osm_length_m((other_tags::hstore)->'maxwidth'),
                       public.parse_osm_length_m((other_tags::hstore)->'width')
                   ) AS parsed_w
            FROM public.roads
            WHERE other_tags IS NOT NULL
        ) sub
        WHERE public.roads.road_id = sub.road_id
          AND sub.parsed_w IS NOT NULL;

        UPDATE public.roads
        SET width_restriction_source = 'CLASS_DEFAULT'
        WHERE width_restriction_source = 'UNKNOWN'
          AND max_width_m IS NOT NULL;

        -- Populate max_weight_t from OSM maxweight tag
        UPDATE public.roads
        SET max_weight_t = parsed_wt,
            weight_restriction_source = 'OSM_TAG'
        FROM (
            SELECT road_id,
                   public.parse_osm_weight_t((other_tags::hstore)->'maxweight') AS parsed_wt
            FROM public.roads
            WHERE other_tags IS NOT NULL
        ) sub
        WHERE public.roads.road_id = sub.road_id
          AND sub.parsed_wt IS NOT NULL;

        UPDATE public.roads
        SET weight_restriction_source = 'CLASS_DEFAULT'
        WHERE weight_restriction_source = 'UNKNOWN'
          AND max_weight_t IS NOT NULL;

        -- Complete OSM oneway directionality parsing (including oneway=-1 / reverse)
        -- For oneway=-1, swap source/target and reverse geometry so forward traversal follows legal direction
        UPDATE public.roads
        SET source = target,
            target = source,
            geom = ST_Reverse(geom),
            is_oneway = TRUE
        WHERE other_tags IS NOT NULL
          AND (other_tags::hstore)->'oneway' IN ('-1', 'reverse')
          AND geom IS NOT NULL;

        UPDATE public.roads
        SET is_oneway = TRUE
        WHERE other_tags IS NOT NULL
          AND (
              (other_tags::hstore)->'oneway' IN ('yes', '1', 'true')
              OR (other_tags::hstore)->'junction' = 'roundabout'
          );
    END IF;
END;
$$;

-- 5. Guarantee strictly positive finite edge costs for pgRouting
UPDATE public.roads
SET distance_m = GREATEST(COALESCE(distance_m, ST_Length(geom::geography), 1.0), 0.1),
    travel_time_s = GREATEST(COALESCE(travel_time_s, 0.5), 0.1),
    traffic_multiplier = GREATEST(COALESCE(traffic_multiplier, 1.0), 0.5),
    current_travel_time_s = GREATEST(
        COALESCE(current_travel_time_s, travel_time_s * COALESCE(traffic_multiplier, 1.0), 0.5),
        0.1
    )
WHERE geom IS NOT NULL;

-- 6. Database-level concurrency safeguard: at most ONE ACTIVE dispatch per ambulance
CREATE UNIQUE INDEX IF NOT EXISTS uq_dispatches_one_active_per_ambulance
    ON public.dispatches (ambulance_id)
    WHERE status = 'ACTIVE';

-- Also prevent multiple ACTIVE dispatches for the same emergency simultaneously
CREATE UNIQUE INDEX IF NOT EXISTS uq_dispatches_one_active_per_emergency
    ON public.dispatches (emergency_id)
    WHERE status = 'ACTIVE';
