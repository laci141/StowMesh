-- Stowmesh — schema v4 for SQL Server 2017+ (description: docs/data-model.md, decisions Z…: docs/decisions.md).
-- Source of truth (nothing is generated). Make every change in schema.pg.sql and schema.mariadb.sql too;
-- tests/test_schema_parity.py compares the catalogs of all three databases after installing.
-- The database must have READ_COMMITTED_SNAPSHOT ON. Keep PARAMETERIZATION SIMPLE: FORCED replaces the constant
-- in WHERE qty > 0 with a parameter and the partial indexes (stock_item …) stop being used (item stock 1.5 → 22 ms, load 180 → 76 writes/s).

IF SCHEMA_ID('stowmesh') IS NULL EXEC('CREATE SCHEMA stowmesh')
GO

CREATE SEQUENCE stowmesh.wave_no_seq START WITH 1
GO

CREATE SEQUENCE stowmesh.tag_code_seq START WITH 1
GO

CREATE SEQUENCE stowmesh.sscc_seq START WITH 1
GO

CREATE TABLE stowmesh.warehouse (
    id SMALLINT NOT NULL IDENTITY(1,1),
    code NVARCHAR(10) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    time_zone NVARCHAR(64) NOT NULL DEFAULT 'Europe/Bratislava',
    CONSTRAINT warehouse_pkey PRIMARY KEY (id),
    CONSTRAINT warehouse_ck1 CHECK (code NOT LIKE '%[^A-Z0-9_]%' COLLATE Latin1_General_BIN2 AND LEN(code) BETWEEN 1 AND 10 AND DATALENGTH(code) = 2 * LEN(code)),
    CONSTRAINT warehouse_code_key UNIQUE (code)
)
GO

-- Z107: the number of this installation: the queue of a scanner belongs to it, not to the address of the server
CREATE TABLE stowmesh.installation (
    id SMALLINT NOT NULL,
    installation UNIQUEIDENTIFIER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT installation_pkey PRIMARY KEY (id),
    CONSTRAINT installation_ck1 CHECK (id = 1)
)
GO

INSERT INTO stowmesh.installation (id, installation) VALUES (1, NEWID())
GO

CREATE TABLE stowmesh.setting (
    warehouse_id SMALLINT NOT NULL,
    name NVARCHAR(40) NOT NULL,
    value NVARCHAR(200) NOT NULL,
    CONSTRAINT setting_pkey PRIMARY KEY (warehouse_id, name),
    CONSTRAINT setting_ck1 CHECK (name IN ('pick_count_pct', 'surplus_pct', 'surplus_qty', 'low_qty_confirm', 'tags_enabled', 'signal_half_life_days', 'recount_daily', 'recount_min_score', 'later_limit', 'live', 'pick_count_cooldown_days', 'returns_unannounced', 'return_damaged_hold', 'receipt_damaged_hold', 'pick_grouping', 'pick_group_key', 'pick_release', 'pick_assign', 'pick_abandon_min', 'route_start', 'route_end', 'pick_alloc', 'pick_alloc_days', 'pick_min_life_days', 'pick_stop_s', 'pick_speed_mps', 'route_version', 'issue_unannounced', 'loan_days', 'hold_erp_codes', 'count_check', 'pick_help_places', 'parcel_check_block', 'short_release', 'sscc_prefix', 'release_labels', 'label_printer', 'receipt_location', 'foreign_tag_pattern', 'label_sheet', 'putaway_reserve_min', 'putaway_new_item', 'abc_days', 'abc_split', 'offline_max_steps', 'offline_max_hours', 'notify_emails', 'notify_events', 'notify_new_goods_hours', 'loans_enabled', 'batch_move', 'receipt_location_shelf', 'profile', 'receipt_part_min', 'notify_erp_wait_hours')),
    CONSTRAINT setting_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
)
GO

CREATE TABLE stowmesh.owner (
    id SMALLINT NOT NULL IDENTITY(1,1),
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    CONSTRAINT owner_pkey PRIMARY KEY (id),
    CONSTRAINT owner_code_key UNIQUE (code)
)
GO

CREATE TABLE stowmesh.hold_code (
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    CONSTRAINT hold_code_pkey PRIMARY KEY (code),
    CONSTRAINT hold_code_ck1 CHECK (code NOT LIKE '%[^A-Z_]%' COLLATE Latin1_General_BIN2 AND LEN(code) BETWEEN 1 AND 20 AND DATALENGTH(code) = 2 * LEN(code))
)
GO

CREATE TABLE stowmesh.return_reason (
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    CONSTRAINT return_reason_pkey PRIMARY KEY (code)
)
GO

CREATE TABLE stowmesh.issue_reason (
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    project_required BIT NOT NULL DEFAULT 0,
    CONSTRAINT issue_reason_pkey PRIMARY KEY (code)
)
GO

-- P4.2: shortage reason on top of the kind (not found / less at the place) — damaged, wrong goods …;
-- the list is kept by the supervisor, the scanner does not offer an inactive reason.
CREATE TABLE stowmesh.short_reason (
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    is_active BIT NOT NULL DEFAULT 1,
    CONSTRAINT short_reason_pkey PRIMARY KEY (code)
)
GO

CREATE TABLE stowmesh.project (
    id INTEGER NOT NULL IDENTITY(1,1),
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    is_active BIT NOT NULL DEFAULT 1,
    external_ref NVARCHAR(64) NULL,
    updated_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT project_pkey PRIMARY KEY (id),
    CONSTRAINT project_code_key UNIQUE (code),
    CONSTRAINT project_ck1 CHECK (LEN(code) BETWEEN 1 AND 20 AND DATALENGTH(code) = 2 * LEN(code))
)
GO

CREATE TABLE stowmesh.app_user (
    id INTEGER NOT NULL IDENTITY(1,1),
    login NVARCHAR(64) NOT NULL,
    display_name NVARCHAR(200) NOT NULL,
    lang NVARCHAR(3) NULL CONSTRAINT app_user_lang_check CHECK (lang NOT LIKE '%[^a-z]%' COLLATE Latin1_General_BIN2 AND LEN(lang) BETWEEN 2 AND 3 AND DATALENGTH(lang) = 2 * LEN(lang)),   -- ISO 639; NULL = language of the device
    pin_hash NVARCHAR(200) NULL,
    badge NVARCHAR(64) NULL,   -- code of the personal card: scanned at login instead of typing the login (the PIN stays)
    email NVARCHAR(254) NULL,   -- lower case; web console single sign-on matches the pass subject to it (docs/web-sso.md)
    prefs NVARCHAR(2000) NULL,   -- the person's own app settings as JSON (sounds, V-Z4/Z5): they follow the person to every device
    is_active BIT NOT NULL DEFAULT 1,
    CONSTRAINT app_user_pkey PRIMARY KEY (id),
    CONSTRAINT app_user_login_key UNIQUE (login)
)
GO

CREATE UNIQUE INDEX app_user_badge ON stowmesh.app_user (badge) WHERE badge IS NOT NULL
GO

CREATE UNIQUE INDEX app_user_email ON stowmesh.app_user (email) WHERE email IS NOT NULL
GO

CREATE TABLE stowmesh.borrower (
    id INTEGER NOT NULL IDENTITY(1,1),
    ident NVARCHAR(64) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    user_id INTEGER NULL,
    note NVARCHAR(500) NULL,
    is_active BIT NOT NULL DEFAULT 1,
    CONSTRAINT borrower_pkey PRIMARY KEY (id),
    CONSTRAINT borrower_ident_key UNIQUE (ident),
    CONSTRAINT borrower_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id)
)
GO

-- Z56 (K13): wrong PINs per login (also a non-existing one) and per device in the window until window_until; subject = 'login:…' or 'device:…'
CREATE TABLE stowmesh.pin_throttle (
    subject NVARCHAR(80) NOT NULL,
    failures SMALLINT NOT NULL DEFAULT '0' CONSTRAINT pin_throttle_failures_check CHECK (failures >= 0),
    locked_until DATETIMEOFFSET NULL,
    window_until DATETIMEOFFSET NULL,
    CONSTRAINT pin_throttle_pkey PRIMARY KEY (subject)
)
GO

-- web: one-time single sign-on pass (docs/web-sso.md) — a jti is accepted once
CREATE TABLE stowmesh.sso_pass (
    jti NVARCHAR(128) NOT NULL,
    issuer NVARCHAR(64) NOT NULL,
    used_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT sso_pass_pkey PRIMARY KEY (jti)
)
GO

CREATE TABLE stowmesh.device (
    id INTEGER NOT NULL IDENTITY(1,1),
    code NVARCHAR(40) NOT NULL,
    kind NVARCHAR(20) NOT NULL CONSTRAINT device_kind_check CHECK (kind IN ('scanner', 'printer', 'pc', 'scale', 'integration')),
    last_seen DATETIMEOFFSET NULL,
    queue_steps INTEGER NULL,
    queue_since DATETIMEOFFSET NULL,
    app_version NVARCHAR(40) NULL,
    CONSTRAINT device_pkey PRIMARY KEY (id),
    CONSTRAINT device_code_key UNIQUE (code)
)
GO

CREATE TABLE stowmesh.status_transition (
    entity NVARCHAR(40) NOT NULL,
    from_status NVARCHAR(20) NOT NULL,
    to_status NVARCHAR(20) NOT NULL,
    CONSTRAINT status_transition_pkey PRIMARY KEY (entity, from_status, to_status)
)
GO

CREATE TABLE stowmesh.parcel_type (
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    tare_kg NUMERIC(8, 3) NOT NULL DEFAULT '0' CONSTRAINT parcel_type_tare_kg_check CHECK (tare_kg >= 0),
    volume_l NUMERIC(10, 3) NULL CONSTRAINT parcel_type_volume_l_check CHECK (volume_l > 0),
    max_kg NUMERIC(8, 3) NULL CONSTRAINT parcel_type_max_kg_check CHECK (max_kg > 0),
    CONSTRAINT parcel_type_pkey PRIMARY KEY (code)
)
GO

CREATE TABLE stowmesh.travel_mode (
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    speed_mps NUMERIC(6, 2) NOT NULL CONSTRAINT travel_mode_speed_mps_check CHECK (speed_mps > 0),
    CONSTRAINT travel_mode_pkey PRIMARY KEY (code),
    CONSTRAINT travel_mode_ck1 CHECK (code NOT LIKE '%[^A-Za-z0-9_]%' COLLATE Latin1_General_BIN2 AND LEN(code) BETWEEN 1 AND 20 AND DATALENGTH(code) = 2 * LEN(code))
)
GO

CREATE TABLE stowmesh.cart_type (
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    slots SMALLINT NOT NULL CONSTRAINT cart_type_slots_check CHECK (slots BETWEEN 1 AND 99),
    max_volume_l NUMERIC(10, 3) NULL CONSTRAINT cart_type_max_volume_l_check CHECK (max_volume_l > 0),
    max_weight_kg NUMERIC(10, 3) NULL CONSTRAINT cart_type_max_weight_kg_check CHECK (max_weight_kg > 0),
    travel_mode NVARCHAR(20) NULL,
    CONSTRAINT cart_type_pkey PRIMARY KEY (code),
    CONSTRAINT cart_type_travel_mode_fkey FOREIGN KEY(travel_mode) REFERENCES stowmesh.travel_mode (code)
)
GO

CREATE TABLE stowmesh.zone (
    id INTEGER NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    code NVARCHAR(10) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    pick_area NVARCHAR(40) NULL,
    CONSTRAINT zone_pkey PRIMARY KEY (id),
    CONSTRAINT zone_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT zone_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT zone_ck1 CHECK (LEN(code) BETWEEN 1 AND 10 AND DATALENGTH(code) = 2 * LEN(code)),
    CONSTRAINT zone_ck2 CHECK (pick_area IS NULL OR LEN(pick_area) BETWEEN 1 AND 40),
    CONSTRAINT zone_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
)
GO

CREATE TABLE stowmesh.item (
    id BIGINT NOT NULL IDENTITY(1,1),
    owner_id SMALLINT NOT NULL,
    sku NVARCHAR(40) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    uom NVARCHAR(10) NOT NULL DEFAULT 'ks',
    weight_kg NUMERIC(10, 3) NULL CONSTRAINT item_weight_kg_check CHECK (weight_kg >= 0),
    volume_l NUMERIC(10, 3) NULL CONSTRAINT item_volume_l_check CHECK (volume_l >= 0),
    tag_tracked BIT NOT NULL DEFAULT 0,
    fragile BIT NOT NULL DEFAULT 0,
    is_active BIT NOT NULL DEFAULT 1,
    category NVARCHAR(40) NULL,
    min_qty NUMERIC(12, 3) NULL CONSTRAINT item_min_qty_check CHECK (min_qty >= 0 AND min_qty <= 1000000),
    purchase_price NUMERIC(14, 4) NULL CONSTRAINT item_purchase_price_check CHECK (purchase_price >= 0),
    currency NCHAR(3) NULL,
    pack_qty NUMERIC(12, 3) NULL CONSTRAINT item_pack_qty_check CHECK (pack_qty > 0 AND pack_qty <= 1000000),
    critical BIT NOT NULL DEFAULT 0,
    updated_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT item_pkey PRIMARY KEY (id),
    CONSTRAINT item_owner_id_sku_key UNIQUE (owner_id, sku),
    CONSTRAINT item_id_owner_id_key UNIQUE (id, owner_id),
    CONSTRAINT item_ck1 CHECK (LEN(sku) BETWEEN 1 AND 40 AND DATALENGTH(sku) = 2 * LEN(sku)),
    CONSTRAINT item_ck2 CHECK ((purchase_price IS NULL AND currency IS NULL) OR (purchase_price IS NOT NULL AND currency IS NOT NULL)),
    CONSTRAINT item_owner_id_fkey FOREIGN KEY(owner_id) REFERENCES stowmesh.owner (id)
)
GO

CREATE TABLE stowmesh.erp_system (
    id SMALLINT NOT NULL IDENTITY(1,1),
    code NVARCHAR(20) NOT NULL,
    adapter NVARCHAR(40) NOT NULL,
    owner_id SMALLINT NOT NULL,
    doc_source NVARCHAR(10) DEFAULT 'erp' NOT NULL,
    -- who cancels an order of this system: the ERP by a message, or the warehouse (the office), and the ERP is told
    cancel_source NVARCHAR(10) DEFAULT 'erp' NOT NULL,
    -- documents the adapter cannot take over from the ERP, as it last said (POST /v1/inbox/waiting)
    waiting_docs INTEGER NULL,
    waiting_since DATETIMEOFFSET NULL,
    waiting_note NVARCHAR(500) NULL,
    -- when its adapter last asked for messages (POST /v1/outbox/fetch)
    adapter_seen_at DATETIMEOFFSET NULL,
    CONSTRAINT erp_system_pkey PRIMARY KEY (id),
    CONSTRAINT erp_system_doc_source_check CHECK (doc_source IN ('erp', 'wms')),
    CONSTRAINT erp_system_cancel_source_check CHECK (cancel_source IN ('erp', 'wms')),
    CONSTRAINT erp_system_id_owner_id_key UNIQUE (id, owner_id),
    CONSTRAINT erp_system_code_key UNIQUE (code),
    CONSTRAINT erp_system_owner_id_fkey FOREIGN KEY(owner_id) REFERENCES stowmesh.owner (id)
)
GO

CREATE TABLE stowmesh.user_role (
    user_id INTEGER NOT NULL,
    role NVARCHAR(20) NOT NULL CONSTRAINT user_role_role_check CHECK (role IN ('picker', 'receiver', 'counter', 'packer', 'supervisor', 'office', 'admin', 'integration', 'lender', 'locations')),
    CONSTRAINT user_role_pkey PRIMARY KEY (user_id, role),
    CONSTRAINT user_role_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id) ON DELETE CASCADE
)
GO

-- B3.4 (review v19 #2): the warehouses a person works in; no row = every warehouse. The server refuses the other ones
-- (commands, reads of their documents) and leaves them out of lists
CREATE TABLE stowmesh.user_warehouse (
    user_id INTEGER NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    CONSTRAINT user_warehouse_pkey PRIMARY KEY (user_id, warehouse_id),
    CONSTRAINT user_warehouse_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id) ON DELETE CASCADE,
    CONSTRAINT user_warehouse_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
)
GO

-- B3.9 (Z98): e-mail notifications of the office - an event is mailed once (alerts.py); _start = switched on
CREATE TABLE stowmesh.notice_sent (
    warehouse_id SMALLINT NOT NULL,
    event_key NVARCHAR(80) NOT NULL,
    sent_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT notice_sent_pkey PRIMARY KEY (warehouse_id, event_key),
    CONSTRAINT notice_sent_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
)
GO

CREATE TABLE stowmesh.work_session (
    id BIGINT NOT NULL IDENTITY(1,1),
    user_id INTEGER NOT NULL,
    device_id INTEGER NOT NULL,
    started_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    ended_at DATETIMEOFFSET NULL,
    CONSTRAINT work_session_pkey PRIMARY KEY (id),
    CONSTRAINT work_session_owner_key UNIQUE (id, device_id, user_id),
    CONSTRAINT work_session_ck1 CHECK (ended_at IS NULL OR ended_at >= started_at),
    CONSTRAINT work_session_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT work_session_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id)
)
GO

CREATE UNIQUE INDEX work_session_open ON stowmesh.work_session (device_id) WHERE ended_at IS NULL
GO

-- API: access token (only its SHA-256 hash in the database). A device without a user may only sign in;
-- with a user and no session = service account (ERP, office); with a session = a person signed in on a device.
-- erp_system_id: the service account of an ERP adapter may use inbox, outbox and documents only of its own ERP system.
CREATE TABLE stowmesh.api_token (
    id BIGINT NOT NULL IDENTITY(1,1),
    token_hash CHAR(64) NOT NULL,
    device_id INTEGER NOT NULL,
    user_id INTEGER NULL,
    session_id BIGINT NULL,
    erp_system_id SMALLINT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    expires_at DATETIMEOFFSET NULL,
    revoked_at DATETIMEOFFSET NULL,
    CONSTRAINT api_token_pkey PRIMARY KEY (id),
    CONSTRAINT api_token_token_hash_key UNIQUE (token_hash),
    CONSTRAINT api_token_ck1 CHECK (session_id IS NULL OR user_id IS NOT NULL),
    CONSTRAINT api_token_ck2 CHECK (erp_system_id IS NULL OR (user_id IS NOT NULL AND session_id IS NULL)),
    CONSTRAINT api_token_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT api_token_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT api_token_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    -- Z57 (K26): a session token belongs to the device and the user of that session
    CONSTRAINT api_token_session_id_fkey FOREIGN KEY(session_id, device_id, user_id)
        REFERENCES stowmesh.work_session (id, device_id, user_id)
)
GO

CREATE INDEX api_token_session ON stowmesh.api_token (session_id)
GO

CREATE TABLE stowmesh.wave_template (
    id INTEGER NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    release_mode NVARCHAR(20) NOT NULL CONSTRAINT wave_template_release_mode_check CHECK (release_mode IN ('manual', 'scheduled', 'count', 'continuous', 'carrier')),
    times NVARCHAR(200) NULL,
    days NVARCHAR(7) NULL,
    min_orders INTEGER NULL CONSTRAINT wave_template_min_orders_check CHECK (min_orders > 0),
    max_wait_min INTEGER NULL CONSTRAINT wave_template_max_wait_min_check CHECK (max_wait_min > 0),
    lead_min INTEGER NULL CONSTRAINT wave_template_lead_min_check CHECK (lead_min >= 0),
    carrier_code NVARCHAR(20) NULL,
    is_active BIT NOT NULL DEFAULT 1,
    last_fired_at DATETIMEOFFSET NULL,
    CONSTRAINT wave_template_pkey PRIMARY KEY (id),
    CONSTRAINT wave_template_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT wave_template_ck1 CHECK (days IS NULL OR (days NOT LIKE '%[^1-7]%' COLLATE Latin1_General_BIN2 AND LEN(days) BETWEEN 1 AND 7)),
    CONSTRAINT wave_template_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
)
GO

CREATE TABLE stowmesh.carrier_departure (
    id INTEGER NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    carrier_code NVARCHAR(20) NOT NULL,
    days NVARCHAR(7) NULL,
    depart_time CHAR(5) NOT NULL,
    lead_min INTEGER NOT NULL DEFAULT '60' CONSTRAINT carrier_departure_lead_min_check CHECK (lead_min >= 0),
    CONSTRAINT carrier_departure_pkey PRIMARY KEY (id),
    CONSTRAINT carrier_departure_ck1 CHECK (days IS NULL OR (days NOT LIKE '%[^1-7]%' COLLATE Latin1_General_BIN2 AND LEN(days) BETWEEN 1 AND 7)),
    CONSTRAINT carrier_departure_ck2 CHECK (depart_time LIKE '[01][0-9]:[0-5][0-9]' OR depart_time LIKE '2[0-3]:[0-5][0-9]'),
    CONSTRAINT carrier_departure_warehouse_id_carrier_code_depart_time_key UNIQUE (warehouse_id, carrier_code, depart_time),
    CONSTRAINT carrier_departure_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
)
GO

CREATE TABLE stowmesh.wave (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    wave_no BIGINT NOT NULL DEFAULT NEXT VALUE FOR stowmesh.wave_no_seq,
    template_id INTEGER NULL,
    release_mode NVARCHAR(20) NOT NULL DEFAULT 'manual' CONSTRAINT wave_release_mode_check CHECK (release_mode IN ('manual', 'scheduled', 'count', 'continuous', 'carrier')),
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT wave_status_check CHECK (status IN ('open', 'released', 'picking', 'done', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    cutoff_at DATETIMEOFFSET NULL,
    created_by INTEGER NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    released_by INTEGER NULL,
    released_at DATETIMEOFFSET NULL,
    done_at DATETIMEOFFSET NULL,
    CONSTRAINT wave_pkey PRIMARY KEY (id),
    CONSTRAINT wave_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT wave_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT wave_template_id_fkey FOREIGN KEY(template_id) REFERENCES stowmesh.wave_template (id),
    CONSTRAINT wave_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT wave_released_by_fkey FOREIGN KEY(released_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT wave_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT wave_ck2 CHECK (status = 'open' OR status = 'cancelled' OR released_at IS NOT NULL),
    CONSTRAINT wave_wave_no_key UNIQUE (wave_no)
)
GO

CREATE INDEX wave_live ON stowmesh.wave (warehouse_id, status) WHERE status IN ('open', 'released', 'picking')
GO

CREATE TABLE stowmesh.shipment (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    group_key CHAR(64) NOT NULL,
    merge_level NVARCHAR(20) NOT NULL CONSTRAINT shipment_merge_level_check CHECK (merge_level IN ('pick', 'handling_unit', 'parcel')),
    carrier_code NVARCHAR(20) NULL,
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT shipment_status_check CHECK (status IN ('open', 'shipped', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    carrier_doc_no NVARCHAR(64) NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    shipped_at DATETIMEOFFSET NULL,
    CONSTRAINT shipment_pkey PRIMARY KEY (id),
    CONSTRAINT shipment_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT shipment_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT shipment_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT shipment_ck2 CHECK (((shipped_at IS NOT NULL) AND (status = 'shipped')) OR (NOT (shipped_at IS NOT NULL) AND NOT (status = 'shipped')))
)
GO

CREATE UNIQUE INDEX shipment_open_key ON stowmesh.shipment (warehouse_id, group_key) WHERE status = 'open'
GO

CREATE TABLE stowmesh.space (
    id INTEGER NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    parent_id INTEGER NULL,
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    level_name NVARCHAR(40) NOT NULL,
    inner_rule NVARCHAR(20) NOT NULL DEFAULT 'graph' CONSTRAINT space_inner_rule_check CHECK (inner_rule IN ('graph', 'fixed', 'sequence', 'coords')),
    inner_params NVARCHAR(max) NOT NULL DEFAULT '{}',
    stop_s NUMERIC(8, 1) NULL CONSTRAINT space_stop_s_check CHECK (stop_s >= 0),
    CONSTRAINT space_pkey PRIMARY KEY (id),
    CONSTRAINT space_inner_params_json CHECK (ISJSON(inner_params) = 1 AND LEFT(LTRIM(TRANSLATE(inner_params, CHAR(9) + CHAR(10) + CHAR(13), '   ')), 1) = '{'),
    CONSTRAINT space_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT space_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT space_ck1 CHECK (code NOT LIKE '%[^-A-Z0-9_]%' COLLATE Latin1_General_BIN2 AND LEN(code) BETWEEN 1 AND 20 AND DATALENGTH(code) = 2 * LEN(code)),
    CONSTRAINT space_ck2 CHECK (parent_id IS NULL OR parent_id <> id),
    CONSTRAINT space_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT space_parent_id_warehouse_id_fkey FOREIGN KEY(parent_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id)
)
GO

CREATE INDEX space_parent ON stowmesh.space (parent_id) WHERE parent_id IS NOT NULL
GO

CREATE TABLE stowmesh.location (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    zone_id INTEGER NULL,
    code NVARCHAR(20) NOT NULL,
    kind NVARCHAR(20) NOT NULL CONSTRAINT location_kind_check CHECK (kind IN ('storage', 'pick', 'receiving', 'shipping', 'cart', 'quarantine', 'tag', 'loan')),
    parent_id BIGINT NULL,
    parent_kind NVARCHAR(20) NULL,
    tag_item_id BIGINT NULL,
    walk_seq INTEGER NULL,
    space_id INTEGER NULL,
    node_id BIGINT NULL,
    x NUMERIC(10, 2) NULL,
    y NUMERIC(10, 2) NULL,
    z NUMERIC(10, 2) NULL,
    cart_type_code NVARCHAR(20) NULL,
    -- B1 variant 4: what the place takes (sum of the quantities, litres, kg); NULL = no limit
    max_qty NUMERIC(12, 3) NULL CONSTRAINT location_max_qty_check CHECK (max_qty > 0 AND max_qty <= 1000000000),
    max_volume_l NUMERIC(10, 3) NULL CONSTRAINT location_max_volume_l_check CHECK (max_volume_l > 0),
    max_weight_kg NUMERIC(10, 3) NULL CONSTRAINT location_max_weight_kg_check CHECK (max_weight_kg > 0),
    -- Z101: the last scan that found the tag where it is recorded (such a step moves nothing)
    tag_seen_at DATETIMEOFFSET NULL,
    is_active BIT NOT NULL DEFAULT 1,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT location_pkey PRIMARY KEY (id),
    CONSTRAINT location_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT location_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT location_id_kind_key UNIQUE (id, kind),
    CONSTRAINT location_id_tag_item_id_key UNIQUE (id, tag_item_id),
    CONSTRAINT location_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id),
    CONSTRAINT location_parent_id_warehouse_id_fkey FOREIGN KEY(parent_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT location_parent_id_parent_kind_fkey FOREIGN KEY(parent_id, parent_kind) REFERENCES stowmesh.location (id, kind),
    CONSTRAINT location_tag_item_id_fkey FOREIGN KEY(tag_item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT location_ck1 CHECK (code NOT LIKE '%[^A-Z0-9-]%' COLLATE Latin1_General_BIN2 AND LEN(code) BETWEEN 1 AND 20 AND DATALENGTH(code) = 2 * LEN(code)),
    CONSTRAINT location_ck2 CHECK ((kind = 'tag' AND parent_id IS NOT NULL AND parent_kind IS NOT NULL AND tag_item_id IS NOT NULL AND zone_id IS NULL) OR (kind <> 'tag' AND parent_id IS NULL AND parent_kind IS NULL AND tag_item_id IS NULL AND zone_id IS NOT NULL)),
    CONSTRAINT location_ck3 CHECK (parent_kind IS NULL OR parent_kind <> 'tag'),
    CONSTRAINT location_ck4 CHECK (kind = 'tag' OR code NOT LIKE 'TG[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]' COLLATE Latin1_General_BIN2),
    CONSTRAINT location_ck5 CHECK (kind <> 'tag' OR (space_id IS NULL AND node_id IS NULL AND x IS NULL AND y IS NULL AND z IS NULL)),
    CONSTRAINT location_ck7 CHECK (node_id IS NULL OR space_id IS NOT NULL),
    CONSTRAINT location_ck6 CHECK (cart_type_code IS NULL OR kind = 'cart'),
    CONSTRAINT location_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT location_cart_type_code_fkey FOREIGN KEY(cart_type_code) REFERENCES stowmesh.cart_type (code),
    CONSTRAINT location_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
)
GO

CREATE UNIQUE INDEX location_tag_code ON stowmesh.location (code) WHERE kind = 'tag'
GO

CREATE INDEX location_parent ON stowmesh.location (parent_id) WHERE parent_id IS NOT NULL
GO

CREATE INDEX location_space ON stowmesh.location (space_id) WHERE space_id IS NOT NULL
GO

CREATE TABLE stowmesh.route_node (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    space_id INTEGER NOT NULL,
    code NVARCHAR(40) NOT NULL,
    kind NVARCHAR(20) NOT NULL DEFAULT 'point' CONSTRAINT route_node_kind_check CHECK (kind IN ('point', 'door', 'aisle_end', 'aisle', 'junction', 'dock', 'lift', 'parking', 'transfer')),
    is_entry BIT NOT NULL DEFAULT 0,
    transfer_s NUMERIC(8, 1) NULL CONSTRAINT route_node_transfer_s_check CHECK (transfer_s >= 0),
    x NUMERIC(10, 2) NULL,
    y NUMERIC(10, 2) NULL,
    z NUMERIC(10, 2) NULL,
    CONSTRAINT route_node_pkey PRIMARY KEY (id),
    CONSTRAINT route_node_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT route_node_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT route_node_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id)
)
GO

CREATE INDEX route_node_space ON stowmesh.route_node (space_id)
GO

ALTER TABLE stowmesh.location ADD CONSTRAINT location_node_id_warehouse_id_fkey FOREIGN KEY(node_id, warehouse_id) REFERENCES stowmesh.route_node (id, warehouse_id)
GO

CREATE INDEX location_node ON stowmesh.location (node_id) WHERE node_id IS NOT NULL
GO

CREATE TABLE stowmesh.route_edge (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    from_node_id BIGINT NOT NULL,
    to_node_id BIGINT NOT NULL,
    meters NUMERIC(10, 2) NULL CONSTRAINT route_edge_meters_check CHECK (meters >= 0),
    seconds NUMERIC(10, 1) NULL CONSTRAINT route_edge_seconds_check CHECK (seconds >= 0),
    one_way BIT NOT NULL DEFAULT 0,
    modes NVARCHAR(200) NULL,
    CONSTRAINT route_edge_pkey PRIMARY KEY (id),
    CONSTRAINT route_edge_from_node_id_to_node_id_key UNIQUE (from_node_id, to_node_id),
    CONSTRAINT route_edge_ck1 CHECK (from_node_id <> to_node_id),
    CONSTRAINT route_edge_ck2 CHECK (meters IS NOT NULL OR seconds IS NOT NULL),
    CONSTRAINT route_edge_from_node_id_warehouse_id_fkey FOREIGN KEY(from_node_id, warehouse_id) REFERENCES stowmesh.route_node (id, warehouse_id),
    CONSTRAINT route_edge_to_node_id_warehouse_id_fkey FOREIGN KEY(to_node_id, warehouse_id) REFERENCES stowmesh.route_node (id, warehouse_id)
)
GO

CREATE INDEX route_edge_to ON stowmesh.route_edge (to_node_id)
GO

CREATE TABLE stowmesh.item_barcode (
    item_id BIGINT NOT NULL,
    barcode NVARCHAR(64) NOT NULL,
    learned_by INTEGER,
    learned_at DATETIMEOFFSET,
    CONSTRAINT item_barcode_pkey PRIMARY KEY (item_id, barcode),
    CONSTRAINT item_barcode_ck1 CHECK (LEN(barcode) BETWEEN 4 AND 64 AND DATALENGTH(barcode) = 2 * LEN(barcode)),
    CONSTRAINT item_barcode_ck2 CHECK (barcode NOT LIKE 'TG[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]' COLLATE Latin1_General_BIN2),
    CONSTRAINT item_barcode_ck3 CHECK ((learned_by IS NULL AND learned_at IS NULL) OR (learned_by IS NOT NULL AND learned_at IS NOT NULL)),
    CONSTRAINT item_barcode_learned_by_fkey FOREIGN KEY(learned_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT item_barcode_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id) ON DELETE CASCADE
)
GO

CREATE INDEX item_barcode_barcode ON stowmesh.item_barcode (barcode)
GO

CREATE TABLE stowmesh.item_text (
    item_id BIGINT NOT NULL,
    lang NVARCHAR(8) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    CONSTRAINT item_text_pkey PRIMARY KEY (item_id, lang),
    CONSTRAINT item_text_ck1 CHECK (LEN(lang) BETWEEN 2 AND 8),
    CONSTRAINT item_text_ck2 CHECK (LEN(name) >= 1),
    CONSTRAINT item_text_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id) ON DELETE CASCADE
)
GO

CREATE TABLE stowmesh.item_image (
    item_id BIGINT NOT NULL,
    seq SMALLINT NOT NULL,
    content_type NVARCHAR(20) NOT NULL,
    data VARBINARY(MAX) NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 NCHAR(64) NOT NULL,
    updated_at DATETIMEOFFSET DEFAULT SYSDATETIMEOFFSET() NOT NULL,
    CONSTRAINT item_image_pkey PRIMARY KEY (item_id, seq),
    CONSTRAINT item_image_ck1 CHECK (seq BETWEEN 1 AND 20),
    CONSTRAINT item_image_ck2 CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp')),
    CONSTRAINT item_image_ck3 CHECK (size_bytes BETWEEN 1 AND 5000000),
    CONSTRAINT item_image_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id) ON DELETE CASCADE
)
GO

CREATE TABLE stowmesh.item_code (
    item_id BIGINT NOT NULL,
    kind NVARCHAR(20) NOT NULL,
    code NVARCHAR(64) NOT NULL,
    CONSTRAINT item_code_pkey PRIMARY KEY (item_id, kind, code),
    CONSTRAINT item_code_ck1 CHECK (LEN(kind) BETWEEN 1 AND 20),
    CONSTRAINT item_code_ck2 CHECK (LEN(code) BETWEEN 1 AND 64),
    CONSTRAINT item_code_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id) ON DELETE CASCADE
)
GO

CREATE INDEX item_code_code ON stowmesh.item_code (code)
GO

CREATE TABLE stowmesh.putaway_rule (
    id INTEGER NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    zone_id INTEGER NULL,
    from_code NVARCHAR(20) NOT NULL,
    to_code NVARCHAR(20) NOT NULL,
    item_class NVARCHAR(20) NULL,
    priority SMALLINT NOT NULL DEFAULT '100',
    CONSTRAINT putaway_rule_pkey PRIMARY KEY (id),
    CONSTRAINT putaway_rule_ck1 CHECK (from_code <= to_code),
    CONSTRAINT putaway_rule_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id),
    CONSTRAINT putaway_rule_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
)
GO

CREATE TABLE stowmesh.erp_item_ref (
    erp_system_id SMALLINT NOT NULL,
    owner_id SMALLINT NOT NULL,
    erp_code NVARCHAR(64) NOT NULL,
    item_id BIGINT NOT NULL,
    erp_version INTEGER NULL,
    CONSTRAINT erp_item_ref_pkey PRIMARY KEY (erp_system_id, erp_code, item_id),
    CONSTRAINT erp_item_ref_erp_system_id_owner_id_fkey FOREIGN KEY(erp_system_id, owner_id) REFERENCES stowmesh.erp_system (id, owner_id),
    CONSTRAINT erp_item_ref_item_id_owner_id_fkey FOREIGN KEY(item_id, owner_id) REFERENCES stowmesh.item (id, owner_id)
)
GO

CREATE INDEX erp_item_ref_item ON stowmesh.erp_item_ref (item_id)
GO

-- Z57 (K11): a step belongs to a scope — a device (step_scope = device_id) or messages from ERP (step_scope = 0)
CREATE TABLE stowmesh.client_command (
    step_scope INTEGER NOT NULL,
    client_step_id UNIQUEIDENTIFIER NOT NULL,
    device_id INTEGER NOT NULL,
    session_id BIGINT NULL,
    command NVARCHAR(40) NOT NULL,
    fingerprint CHAR(64) NOT NULL,
    final BIT NOT NULL DEFAULT 1,
    client_time DATETIMEOFFSET NULL,
    scan_time DATETIMEOFFSET NULL,
    received_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    result NVARCHAR(max) NOT NULL,
    CONSTRAINT client_command_pkey PRIMARY KEY (step_scope, client_step_id),
    CONSTRAINT client_command_scope_ck CHECK (step_scope = device_id OR step_scope = 0),
    CONSTRAINT client_command_result_json CHECK (ISJSON(result) = 1),
    CONSTRAINT client_command_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT client_command_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
)
GO

CREATE INDEX client_command_age ON stowmesh.client_command (received_at)
GO

-- Z107: a step is found by its id also when the scanner was connected as another device
CREATE INDEX client_command_step ON stowmesh.client_command (client_step_id)
GO

-- Z104: steps of the scanners the server refused (stowmesh/refusals.py); late = sent long after the scan (from the
-- queue of a scanner without network), those the office settles.
CREATE TABLE stowmesh.refused_step (
    id BIGINT NOT NULL IDENTITY(1,1),
    device_id INTEGER NOT NULL,
    client_step_id UNIQUEIDENTIFIER NOT NULL,
    user_id INTEGER NULL,
    warehouse_id SMALLINT NULL,
    command NVARCHAR(40) NOT NULL,
    args NVARCHAR(4000) NOT NULL,
    step_lines NVARCHAR(max) NULL,
    code NVARCHAR(40) NOT NULL,
    message NVARCHAR(4000) NOT NULL,
    client_time DATETIMEOFFSET NULL,
    refused_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    tries INTEGER NOT NULL DEFAULT 1,
    late BIT NOT NULL DEFAULT 0,
    dropped_at DATETIMEOFFSET NULL,
    settled_at DATETIMEOFFSET NULL,
    settled_by INTEGER NULL,
    note NVARCHAR(500) NULL,
    CONSTRAINT refused_step_pkey PRIMARY KEY (id),
    CONSTRAINT refused_step_step_key UNIQUE (device_id, client_step_id),
    CONSTRAINT refused_step_ck1 CHECK (settled_at IS NULL OR (settled_by IS NOT NULL AND note IS NOT NULL)),
    CONSTRAINT refused_step_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT refused_step_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT refused_step_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT refused_step_settled_by_fkey FOREIGN KEY(settled_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX refused_step_time ON stowmesh.refused_step (refused_at)
GO

CREATE INDEX refused_step_step ON stowmesh.refused_step (client_step_id)
GO

CREATE INDEX refused_step_waiting ON stowmesh.refused_step (settled_at, late)
GO

CREATE INDEX refused_step_dropped ON stowmesh.refused_step (dropped_at)
GO

CREATE TABLE stowmesh.status_history (
    id BIGINT NOT NULL IDENTITY(1,1),
    entity NVARCHAR(40) NOT NULL,
    entity_id BIGINT NOT NULL,
    sub_id BIGINT NULL,
    from_status NVARCHAR(20) NULL,
    to_status NVARCHAR(20) NOT NULL,
    changed_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    user_id INTEGER NULL,
    device_id INTEGER NULL,
    session_id BIGINT NULL,
    reason NVARCHAR(500) NULL,
    CONSTRAINT status_history_pkey PRIMARY KEY (id),
    CONSTRAINT status_history_ck1 CHECK (to_status NOT IN ('cancelled', 'rejected') OR reason IS NOT NULL),
    CONSTRAINT status_history_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT status_history_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT status_history_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
)
GO

CREATE INDEX status_history_entity ON stowmesh.status_history (entity, entity_id)
GO

CREATE TABLE stowmesh.tag_print (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    first_no BIGINT NOT NULL,
    last_no BIGINT NOT NULL,
    printed_by INTEGER NOT NULL,
    device_id INTEGER NULL,
    printed_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    batch_id BIGINT NULL,
    CONSTRAINT tag_print_pkey PRIMARY KEY (id),
    CONSTRAINT tag_print_ck1 CHECK (first_no >= 1 AND first_no <= last_no AND last_no <= 999999999),
    CONSTRAINT tag_print_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT tag_print_printed_by_fkey FOREIGN KEY(printed_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT tag_print_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id)
)
GO

CREATE INDEX tag_print_range ON stowmesh.tag_print (first_no, last_no)
GO

CREATE TABLE stowmesh.tag_import (
    code NVARCHAR(20) NOT NULL,
    source NVARCHAR(40) NOT NULL,
    imported_by INTEGER NOT NULL,
    imported_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT tag_import_pkey PRIMARY KEY (code),
    CONSTRAINT tag_import_ck1 CHECK (code NOT LIKE '%[^A-Z0-9-]%' COLLATE Latin1_General_BIN2 AND LEN(code) BETWEEN 1 AND 20 AND DATALENGTH(code) = 2 * LEN(code) AND code NOT LIKE 'TG[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]' COLLATE Latin1_General_BIN2),
    CONSTRAINT tag_import_imported_by_fkey FOREIGN KEY(imported_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE TABLE stowmesh.inbound_order (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    erp_system_id SMALLINT NOT NULL,
    erp_doc_id NVARCHAR(64) NOT NULL,
    erp_doc_no NVARCHAR(40) NOT NULL,
    erp_version INTEGER NOT NULL DEFAULT '1' CONSTRAINT inbound_order_erp_version_check CHECK (erp_version >= 1),
    kind NVARCHAR(20) NOT NULL CONSTRAINT inbound_order_kind_check CHECK (kind IN ('purchase', 'customer_return', 'transfer_in')),
    supplier_ref NVARCHAR(100) NULL,
    expected_at DATETIMEOFFSET NULL,
    hold_on_receipt NVARCHAR(20) NULL,
    origin NVARCHAR(10) NOT NULL DEFAULT 'erp' CONSTRAINT inbound_order_origin_check CHECK (origin IN ('erp', 'wms')),
    orig_doc_no NVARCHAR(40) NULL,
    note NVARCHAR(500) NULL,
    status NVARCHAR(20) NOT NULL DEFAULT 'expected' CONSTRAINT inbound_order_status_check CHECK (status IN ('expected', 'receiving', 'received', 'closed', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    discrepancies_confirmed_by INTEGER NULL,
    discrepancies_confirmed_at DATETIMEOFFSET NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT inbound_order_pkey PRIMARY KEY (id),
    CONSTRAINT inbound_order_erp_system_id_erp_doc_id_key UNIQUE (erp_system_id, erp_doc_id),
    CONSTRAINT inbound_order_ck1 CHECK (((discrepancies_confirmed_by IS NULL) AND (discrepancies_confirmed_at IS NULL)) OR (NOT (discrepancies_confirmed_by IS NULL) AND NOT (discrepancies_confirmed_at IS NULL))),
    CONSTRAINT inbound_order_ck2 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    -- Z40: a document created in the warehouse is only a customer return
    CONSTRAINT inbound_order_ck3 CHECK (origin = 'erp' OR kind IN ('customer_return', 'purchase')),
    CONSTRAINT inbound_order_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT inbound_order_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT inbound_order_hold_on_receipt_fkey FOREIGN KEY(hold_on_receipt) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT inbound_order_discrepancies_confirmed_by_fkey FOREIGN KEY(discrepancies_confirmed_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX inbound_order_doc_no ON stowmesh.inbound_order (erp_doc_no)
GO

CREATE TABLE stowmesh.receipt_part (
    id BIGINT NOT NULL IDENTITY(1,1),
    order_id BIGINT NOT NULL,
    part_no INTEGER NOT NULL CONSTRAINT receipt_part_part_no_check CHECK (part_no >= 1),
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT receipt_part_status_check CHECK (status IN ('open', 'queued', 'confirmed', 'rejected')),
    send_no INTEGER NOT NULL DEFAULT '1' CONSTRAINT receipt_part_send_no_check CHECK (send_no >= 1),
    cancel_reason NVARCHAR(500) NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    queued_at DATETIMEOFFSET NULL,
    confirmed_at DATETIMEOFFSET NULL,
    CONSTRAINT receipt_part_pkey PRIMARY KEY (id),
    CONSTRAINT receipt_part_order_id_part_no_key UNIQUE (order_id, part_no),
    CONSTRAINT receipt_part_ck1 CHECK ((status = 'open' AND queued_at IS NULL) OR (status <> 'open' AND queued_at IS NOT NULL)),
    CONSTRAINT receipt_part_ck2 CHECK ((status = 'confirmed' AND confirmed_at IS NOT NULL) OR (status <> 'confirmed' AND confirmed_at IS NULL)),
    CONSTRAINT receipt_part_ck3 CHECK (NOT (status IN ('rejected')) OR cancel_reason IS NOT NULL),
    CONSTRAINT receipt_part_order_id_fkey FOREIGN KEY(order_id) REFERENCES stowmesh.inbound_order (id)
)
GO

CREATE UNIQUE INDEX receipt_part_open ON stowmesh.receipt_part (order_id) WHERE status = 'open'
GO

CREATE TABLE stowmesh.outbound_order (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    erp_system_id SMALLINT NOT NULL,
    erp_doc_id NVARCHAR(64) NOT NULL,
    erp_doc_no NVARCHAR(40) NOT NULL,
    erp_version INTEGER NOT NULL DEFAULT '1' CONSTRAINT outbound_order_erp_version_check CHECK (erp_version >= 1),
    kind NVARCHAR(20) NOT NULL CONSTRAINT outbound_order_kind_check CHECK (kind IN ('sale', 'transfer_out', 'return_to_supplier')),
    customer_ref NVARCHAR(100) NULL,
    ship_to NVARCHAR(max) NULL,
    carrier_code NVARCHAR(20) NULL,
    channel NVARCHAR(40) NULL,
    attrs NVARCHAR(max) NULL,
    priority SMALLINT NOT NULL DEFAULT '50' CONSTRAINT outbound_order_priority_check CHECK (priority BETWEEN 0 AND 100),
    due_at DATETIMEOFFSET NULL,
    wave_id BIGINT NULL,
    shipment_id BIGINT NULL,
    status NVARCHAR(20) NOT NULL DEFAULT 'new' CONSTRAINT outbound_order_status_check CHECK (status IN ('new', 'allocated', 'short', 'released', 'picking', 'picked', 'packed', 'confirmed', 'shipped', 'cancel_pending', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    picker_id INTEGER NULL,
    note NVARCHAR(4000) NULL,
    priority_set_by INTEGER NULL,
    priority_set_at DATETIMEOFFSET NULL,
    erp_priority SMALLINT NULL CONSTRAINT outbound_order_erp_priority_check CHECK (erp_priority BETWEEN 0 AND 100),
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    updated_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT outbound_order_pkey PRIMARY KEY (id),
    CONSTRAINT outbound_order_priority_set_by_fkey FOREIGN KEY(priority_set_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT outbound_order_ship_to_json CHECK (ISJSON(ship_to) = 1 AND LEFT(LTRIM(TRANSLATE(ship_to, CHAR(9) + CHAR(10) + CHAR(13), '   ')), 1) = '{'),
    CONSTRAINT outbound_order_attrs_json CHECK (ISJSON(attrs) = 1 AND LEFT(LTRIM(TRANSLATE(attrs, CHAR(9) + CHAR(10) + CHAR(13), '   ')), 1) = '{'),
    CONSTRAINT outbound_order_erp_system_id_erp_doc_id_key UNIQUE (erp_system_id, erp_doc_id),
    CONSTRAINT outbound_order_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT outbound_order_wave_id_warehouse_id_fkey FOREIGN KEY(wave_id, warehouse_id) REFERENCES stowmesh.wave (id, warehouse_id),
    CONSTRAINT outbound_order_shipment_id_warehouse_id_fkey FOREIGN KEY(shipment_id, warehouse_id) REFERENCES stowmesh.shipment (id, warehouse_id),
    CONSTRAINT outbound_order_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT outbound_order_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT outbound_order_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT outbound_order_picker_id_fkey FOREIGN KEY(picker_id) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX outbound_order_wave ON stowmesh.outbound_order (wave_id) WHERE wave_id IS NOT NULL
GO

CREATE INDEX outbound_order_shipment ON stowmesh.outbound_order (shipment_id) WHERE shipment_id IS NOT NULL
GO

CREATE INDEX outbound_order_doc_no ON stowmesh.outbound_order (erp_doc_no)
GO

CREATE INDEX outbound_order_live ON stowmesh.outbound_order (warehouse_id, status, priority DESC, due_at) WHERE status IN ('new', 'allocated', 'short', 'released', 'picking', 'picked', 'packed', 'confirmed', 'cancel_pending')
GO

CREATE TABLE stowmesh.inbox_message (
    id BIGINT NOT NULL IDENTITY(1,1),
    erp_system_id SMALLINT NOT NULL,
    doc_kind NVARCHAR(20) NOT NULL CONSTRAINT inbox_message_doc_kind_check CHECK (doc_kind IN ('item', 'inbound_order', 'outbound_order', 'receipt_part')),
    action NVARCHAR(10) NOT NULL CONSTRAINT inbox_message_action_check CHECK (action IN ('upsert', 'cancel', 'ack', 'nack')),
    erp_doc_id NVARCHAR(64) NOT NULL,
    erp_version INTEGER NOT NULL CONSTRAINT inbox_message_erp_version_check CHECK (erp_version >= 1),
    payload NVARCHAR(max) NOT NULL,
    status NVARCHAR(20) NOT NULL DEFAULT 'received' CONSTRAINT inbox_message_status_check CHECK (status IN ('received', 'failed', 'applied', 'rejected', 'superseded')),
    line_results NVARCHAR(max) NULL,
    attempts INTEGER NOT NULL DEFAULT '0' CONSTRAINT inbox_message_attempts_check CHECK (attempts >= 0),
    last_error NVARCHAR(2000) NULL,
    received_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    processed_at DATETIMEOFFSET NULL,
    CONSTRAINT inbox_message_pkey PRIMARY KEY (id),
    CONSTRAINT inbox_message_payload_json CHECK (ISJSON(payload) = 1),
    CONSTRAINT inbox_message_line_results_json CHECK (ISJSON(line_results) = 1),
    CONSTRAINT inbox_message_erp_system_id_doc_kind_erp_doc_id_erp_version_key UNIQUE (erp_system_id, doc_kind, erp_doc_id, erp_version),
    CONSTRAINT inbox_message_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id)
)
GO

CREATE INDEX inbox_pending ON stowmesh.inbox_message (doc_kind, received_at) WHERE status IN ('received', 'failed')
GO

CREATE TABLE stowmesh.outbox_message (
    id BIGINT NOT NULL IDENTITY(1,1),
    erp_system_id SMALLINT NOT NULL,
    message_type NVARCHAR(40) NOT NULL CONSTRAINT outbox_message_message_type_check CHECK (message_type IN ('order.ack', 'order.nack', 'receipt.progress', 'receipt.closed', 'pick.confirmed', 'shipment.confirmed', 'order.cancel.result', 'order.version.rejected', 'stock.available', 'stock.snapshot', 'stock.issued', 'stock.hold_changed', 'stock.adjusted')),
    aggregate_kind NVARCHAR(20) NOT NULL CONSTRAINT outbox_message_aggregate_kind_check CHECK (aggregate_kind IN ('inbound_order', 'outbound_order', 'stock', 'stock_issue', 'difference_batch')),
    aggregate_id BIGINT NOT NULL,
    seq INTEGER NOT NULL CONSTRAINT outbox_message_seq_check CHECK (seq >= 1),
    payload NVARCHAR(max) NOT NULL,
    idempotency_key NVARCHAR(100) NULL,
    status NVARCHAR(20) NOT NULL DEFAULT 'pending' CONSTRAINT outbox_message_status_check CHECK (status IN ('pending', 'sent', 'acked', 'rejected', 'dead', 'resolved')),
    attempts INTEGER NOT NULL DEFAULT '0' CONSTRAINT outbox_message_attempts_check CHECK (attempts >= 0),
    lease_token NVARCHAR(32) NULL,
    handed_at DATETIMEOFFSET NULL,
    -- the adapter put it off for the first time: the ERP does not process it since
    put_off_at DATETIMEOFFSET NULL,
    next_attempt_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    last_error NVARCHAR(2000) NULL,
    resolved_by INTEGER NULL,
    resolved_note NVARCHAR(500) NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT outbox_message_pkey PRIMARY KEY (id),
    CONSTRAINT outbox_message_payload_json CHECK (ISJSON(payload) = 1),
    CONSTRAINT outbox_message_ck1 CHECK ((status = 'resolved' AND resolved_by IS NOT NULL AND resolved_note IS NOT NULL) OR (status <> 'resolved' AND resolved_by IS NULL AND resolved_note IS NULL)),
    CONSTRAINT outbox_message_erp_system_id_aggregate_kind_aggregate_id_seq_ke UNIQUE (erp_system_id, aggregate_kind, aggregate_id, seq),
    CONSTRAINT outbox_message_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT outbox_message_resolved_by_fkey FOREIGN KEY(resolved_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX outbox_due ON stowmesh.outbox_message (message_type, next_attempt_at) WHERE status IN ('pending', 'sent')
GO

-- review v23 A18: what the ERP did not take, on the board and in the e-mails; the queue keeps every message ever sent
CREATE INDEX outbox_failed ON stowmesh.outbox_message (status, id) WHERE status IN ('rejected', 'dead')
GO

-- K6: a repeated send has its own key (send number), ERP deduplicates by it
CREATE UNIQUE INDEX outbox_idempotency ON stowmesh.outbox_message (erp_system_id, idempotency_key) WHERE idempotency_key IS NOT NULL
GO

CREATE TABLE stowmesh.event_log (
    id BIGINT NOT NULL IDENTITY(1,1),
    occurred_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    event_type NVARCHAR(40) NOT NULL,
    user_id INTEGER NULL,
    device_id INTEGER NULL,
    session_id BIGINT NULL,
    payload NVARCHAR(max) NOT NULL DEFAULT '{}',
    CONSTRAINT event_log_pkey PRIMARY KEY (id, occurred_at),
    CONSTRAINT event_log_payload_json CHECK (ISJSON(payload) = 1),
    CONSTRAINT event_log_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT event_log_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT event_log_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
)
GO

-- record of app use (screens, scans, taps, server responses) — basis for improving the screens;
-- (device_id, run_id, seq) = order within one run of the app, a repeated send of a batch is written once
CREATE TABLE stowmesh.ui_event (
    id BIGINT NOT NULL IDENTITY(1,1),
    device_id INTEGER NOT NULL,
    user_id INTEGER NULL,
    session_id BIGINT NULL,
    run_id NVARCHAR(32) NOT NULL,
    seq INTEGER NOT NULL CONSTRAINT ui_event_seq_check CHECK (seq >= 0),
    occurred_at DATETIMEOFFSET NOT NULL,
    received_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    clock_skew_ms BIGINT NOT NULL,
    screen NVARCHAR(60) NULL,
    kind NVARCHAR(20) NOT NULL CONSTRAINT ui_event_kind_check CHECK (kind IN ('app', 'screen', 'back', 'tap', 'scan', 'api', 'error', 'msg')),
    payload NVARCHAR(max) NOT NULL DEFAULT '{}',
    CONSTRAINT ui_event_pkey PRIMARY KEY (id),
    CONSTRAINT ui_event_device_id_run_id_seq_key UNIQUE (device_id, run_id, seq),
    CONSTRAINT ui_event_payload_json CHECK (ISJSON(payload) = 1),
    CONSTRAINT ui_event_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT ui_event_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT ui_event_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
)
GO

CREATE INDEX ui_event_time ON stowmesh.ui_event (occurred_at)
GO

CREATE INDEX ui_event_user ON stowmesh.ui_event (user_id, occurred_at) WHERE user_id IS NOT NULL
GO

CREATE TABLE stowmesh.inbound_line (
    id BIGINT NOT NULL IDENTITY(1,1),
    order_id BIGINT NOT NULL,
    line_no INTEGER NOT NULL CONSTRAINT inbound_line_line_no_check CHECK (line_no > 0),
    erp_line_id NVARCHAR(64) NULL,
    erp_item_code NVARCHAR(64) NOT NULL,
    item_id BIGINT NULL,
    qty_expected NUMERIC(12, 3) NOT NULL CONSTRAINT inbound_line_qty_expected_check CHECK (qty_expected >= 0 AND qty_expected <= 1000000),
    qty_received NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT inbound_line_qty_received_check CHECK (qty_received >= 0 AND qty_received <= 1000000),
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT inbound_line_status_check CHECK (status IN ('open', 'partial', 'complete', 'error', 'cancelled')),
    error_text NVARCHAR(1000) NULL,
    cancel_reason NVARCHAR(500) NULL,
    return_reason NVARCHAR(20) NULL,
    return_condition NVARCHAR(20) NULL CONSTRAINT inbound_line_return_condition_check CHECK (return_condition IN ('sellable', 'damaged')),
    CONSTRAINT inbound_line_pkey PRIMARY KEY (id),
    CONSTRAINT inbound_line_order_id_line_no_key UNIQUE (order_id, line_no),
    CONSTRAINT inbound_line_id_item_id_key UNIQUE (id, item_id),
    CONSTRAINT inbound_line_ck1 CHECK (item_id IS NOT NULL OR status IN ('error', 'cancelled')),
    CONSTRAINT inbound_line_ck2 CHECK (status <> 'error' OR error_text IS NOT NULL),
    CONSTRAINT inbound_line_ck3 CHECK (erp_line_id IS NOT NULL OR qty_expected = 0),
    CONSTRAINT inbound_line_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT inbound_line_order_id_fkey FOREIGN KEY(order_id) REFERENCES stowmesh.inbound_order (id),
    CONSTRAINT inbound_line_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT inbound_line_return_reason_fkey FOREIGN KEY(return_reason) REFERENCES stowmesh.return_reason (code)
)
GO

CREATE UNIQUE INDEX inbound_line_erp_line ON stowmesh.inbound_line (order_id, erp_line_id) WHERE erp_line_id IS NOT NULL
GO

CREATE TABLE stowmesh.outbound_line (
    id BIGINT NOT NULL IDENTITY(1,1),
    order_id BIGINT NOT NULL,
    line_no INTEGER NOT NULL CONSTRAINT outbound_line_line_no_check CHECK (line_no > 0),
    erp_line_id NVARCHAR(64) NOT NULL,
    erp_item_code NVARCHAR(64) NOT NULL,
    item_id BIGINT NULL,
    qty_ordered NUMERIC(12, 3) NOT NULL CONSTRAINT outbound_line_qty_ordered_check CHECK (qty_ordered > 0 AND qty_ordered <= 1000000),
    qty_allocated NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT outbound_line_qty_allocated_check CHECK (qty_allocated >= 0 AND qty_allocated <= 1000000),
    qty_picked NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT outbound_line_qty_picked_check CHECK (qty_picked >= 0 AND qty_picked <= 1000000),
    qty_short NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT outbound_line_qty_short_check CHECK (qty_short >= 0 AND qty_short <= 1000000),
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT outbound_line_status_check CHECK (status IN ('open', 'allocated', 'short', 'picked', 'error', 'cancelled')),
    error_text NVARCHAR(1000) NULL,
    cancel_reason NVARCHAR(500) NULL,
    note NVARCHAR(1000) NULL,
    short_reason NVARCHAR(20) NULL,
    CONSTRAINT outbound_line_pkey PRIMARY KEY (id),
    CONSTRAINT outbound_line_short_reason_fkey FOREIGN KEY(short_reason) REFERENCES stowmesh.short_reason (code),
    CONSTRAINT outbound_line_order_id_line_no_key UNIQUE (order_id, line_no),
    CONSTRAINT outbound_line_order_id_erp_line_id_key UNIQUE (order_id, erp_line_id),
    CONSTRAINT outbound_line_id_item_id_key UNIQUE (id, item_id),
    CONSTRAINT outbound_line_ck1 CHECK (item_id IS NOT NULL OR status IN ('error', 'cancelled')),
    CONSTRAINT outbound_line_ck2 CHECK (status <> 'error' OR error_text IS NOT NULL),
    CONSTRAINT outbound_line_ck3 CHECK (qty_allocated + qty_picked + qty_short <= qty_ordered),
    CONSTRAINT outbound_line_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT outbound_line_order_id_fkey FOREIGN KEY(order_id) REFERENCES stowmesh.outbound_order (id),
    CONSTRAINT outbound_line_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT outbound_line_id_order_id_key UNIQUE (id, order_id)
)
GO

CREATE INDEX outbound_line_item ON stowmesh.outbound_line (item_id) WHERE status IN ('open', 'short')
GO

-- V-D2 (docs/decisions.md): order part = order × picking area (zone.pick_area) × picker; parcels of the part V-D3.
CREATE TABLE stowmesh.order_part (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    outbound_order_id BIGINT NOT NULL,
    pick_area NVARCHAR(40) NULL,
    picker_id INTEGER NOT NULL,
    started_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT order_part_pkey PRIMARY KEY (id),
    CONSTRAINT order_part_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT order_part_picker_id_fkey FOREIGN KEY(picker_id) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX order_part_order ON stowmesh.order_part (outbound_order_id)
GO

CREATE TABLE stowmesh.parcel (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    sscc CHAR(18) NOT NULL,
    outbound_order_id BIGINT NULL,
    shipment_id BIGINT NULL,
    order_part_id BIGINT NULL,
    parcel_type_code NVARCHAR(20) NULL,
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT parcel_status_check CHECK (status IN ('open', 'closed', 'shipped', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    tracking_no NVARCHAR(64) NULL,
    carrier_code NVARCHAR(20) NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    closed_at DATETIMEOFFSET NULL,
    shipped_at DATETIMEOFFSET NULL,
    cancelled_at DATETIMEOFFSET NULL,
    handover_request_id BIGINT NULL,
    CONSTRAINT parcel_pkey PRIMARY KEY (id),
    CONSTRAINT parcel_order_part_id_fkey FOREIGN KEY(order_part_id) REFERENCES stowmesh.order_part (id),
    CONSTRAINT parcel_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT parcel_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT parcel_shipment_id_warehouse_id_fkey FOREIGN KEY(shipment_id, warehouse_id) REFERENCES stowmesh.shipment (id, warehouse_id),
    CONSTRAINT parcel_ck6 CHECK ((CASE WHEN outbound_order_id IS NULL THEN 0 ELSE 1 END + CASE WHEN shipment_id IS NULL THEN 0 ELSE 1 END) = 1),
    CONSTRAINT parcel_ck1 CHECK (sscc NOT LIKE '%[^0-9]%' AND LEN(sscc) = 18),
    CONSTRAINT parcel_ck2 CHECK (((closed_at IS NOT NULL) AND (status IN ('closed', 'shipped'))) OR (NOT (closed_at IS NOT NULL) AND NOT (status IN ('closed', 'shipped')))),
    CONSTRAINT parcel_ck3 CHECK (((shipped_at IS NOT NULL) AND (status = 'shipped')) OR (NOT (shipped_at IS NOT NULL) AND NOT (status = 'shipped'))),
    CONSTRAINT parcel_ck4 CHECK (((cancelled_at IS NOT NULL) AND (status = 'cancelled')) OR (NOT (cancelled_at IS NOT NULL) AND NOT (status = 'cancelled'))),
    CONSTRAINT parcel_ck5 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT parcel_sscc_key UNIQUE (sscc),
    CONSTRAINT parcel_parcel_type_code_fkey FOREIGN KEY(parcel_type_code) REFERENCES stowmesh.parcel_type (code)
)
GO

CREATE INDEX parcel_order ON stowmesh.parcel (outbound_order_id)
GO

CREATE INDEX parcel_shipment ON stowmesh.parcel (shipment_id) WHERE shipment_id IS NOT NULL
GO

-- Parcel check (docs/decisions.md, V-C1): the picker rescans a parcel blind (items only / with count), on their own or
-- when the office asks; a difference is only a warning (neither stock nor ERP change), shipping is blocked by the setting parcel_check_block.
CREATE TABLE stowmesh.parcel_check (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    parcel_id BIGINT NOT NULL,
    mode NVARCHAR(10) NOT NULL CONSTRAINT parcel_check_mode_check CHECK (mode IN ('items', 'qty')),
    status NVARCHAR(20) NOT NULL DEFAULT 'assigned' CONSTRAINT parcel_check_status_check CHECK (status IN ('assigned', 'ok', 'diff', 'resolved', 'cancelled')),
    assigned_to INTEGER NULL,
    created_by INTEGER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    note NVARCHAR(500) NULL,
    checked_by INTEGER NULL,
    checked_at DATETIMEOFFSET NULL,
    result NVARCHAR(max) NULL,
    resolved_by INTEGER NULL,
    resolved_at DATETIMEOFFSET NULL,
    resolve_note NVARCHAR(500) NULL,
    CONSTRAINT parcel_check_pkey PRIMARY KEY (id),
    CONSTRAINT parcel_check_ck1 CHECK (status IN ('assigned', 'cancelled') OR (checked_by IS NOT NULL AND checked_at IS NOT NULL)),
    CONSTRAINT parcel_check_parcel_id_warehouse_id_fkey FOREIGN KEY(parcel_id, warehouse_id) REFERENCES stowmesh.parcel (id, warehouse_id),
    CONSTRAINT parcel_check_assigned_to_fkey FOREIGN KEY(assigned_to) REFERENCES stowmesh.app_user (id),
    CONSTRAINT parcel_check_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT parcel_check_checked_by_fkey FOREIGN KEY(checked_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT parcel_check_resolved_by_fkey FOREIGN KEY(resolved_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX parcel_check_parcel ON stowmesh.parcel_check (parcel_id)
GO

CREATE INDEX parcel_check_open ON stowmesh.parcel_check (warehouse_id, status) WHERE status IN ('assigned', 'diff')
GO

-- Z86: new goods — the picker captures goods the warehouse does not know (photos, maker's barcode, our label, count,
-- optionally a place); stock does not change until the office handles it (item + code + photos, with a place a receipt).
CREATE TABLE stowmesh.new_goods (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    status NVARCHAR(10) NOT NULL DEFAULT 'waiting' CONSTRAINT new_goods_status_check CHECK (status IN ('waiting', 'done', 'rejected')),
    barcode NVARCHAR(64) NULL,
    tag_code NVARCHAR(20) NULL,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT new_goods_qty_check CHECK (qty > 0 AND qty <= 1000000),
    location_id BIGINT NULL,
    note NVARCHAR(500) NULL,
    created_by INTEGER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    item_id BIGINT NULL,
    receipt_id BIGINT NULL,
    resolved_by INTEGER NULL,
    resolved_at DATETIMEOFFSET NULL,
    resolve_note NVARCHAR(500) NULL,
    CONSTRAINT new_goods_pkey PRIMARY KEY (id),
    CONSTRAINT new_goods_ck1 CHECK (status = 'waiting' OR (resolved_by IS NOT NULL AND resolved_at IS NOT NULL)),
    CONSTRAINT new_goods_ck2 CHECK (status <> 'done' OR item_id IS NOT NULL),
    CONSTRAINT new_goods_ck3 CHECK (status <> 'rejected' OR resolve_note IS NOT NULL),
    CONSTRAINT new_goods_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT new_goods_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT new_goods_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT new_goods_receipt_id_fkey FOREIGN KEY(receipt_id) REFERENCES stowmesh.inbound_order (id),
    CONSTRAINT new_goods_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT new_goods_resolved_by_fkey FOREIGN KEY(resolved_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX new_goods_open ON stowmesh.new_goods (warehouse_id, status, barcode)
GO

CREATE TABLE stowmesh.new_goods_photo (
    new_goods_id BIGINT NOT NULL,
    seq SMALLINT NOT NULL,
    content_type NVARCHAR(20) NOT NULL,
    data VARBINARY(MAX) NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 NCHAR(64) NOT NULL,
    CONSTRAINT new_goods_photo_pkey PRIMARY KEY (new_goods_id, seq),
    CONSTRAINT new_goods_photo_ck1 CHECK (seq BETWEEN 1 AND 5),
    CONSTRAINT new_goods_photo_ck2 CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp')),
    CONSTRAINT new_goods_photo_ck3 CHECK (size_bytes BETWEEN 1 AND 5000000),
    CONSTRAINT new_goods_photo_new_goods_id_fkey FOREIGN KEY(new_goods_id) REFERENCES stowmesh.new_goods (id)
)
GO

-- riadené zaskladnenie (Z91): miesto plné pre artikel
CREATE TABLE stowmesh.putaway_full (
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    qty_at_mark NUMERIC(15, 3) NOT NULL CONSTRAINT putaway_full_qty_at_mark_check CHECK (qty_at_mark >= 0),
    marked_by INTEGER NOT NULL,
    marked_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT putaway_full_pkey PRIMARY KEY (location_id, item_id),
    CONSTRAINT putaway_full_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT putaway_full_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT putaway_full_marked_by_fkey FOREIGN KEY(marked_by) REFERENCES stowmesh.app_user (id)
)
GO

-- review v19 M3: an empty place suggested to an item is held for it a while (setting putaway_reserve_min) — another
-- item does not get it meanwhile, so two workers putting away at once do not get the same empty place
CREATE TABLE stowmesh.putaway_reserve (
    location_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    item_id BIGINT NOT NULL,
    reserved_by INTEGER NOT NULL,
    expires_at DATETIMEOFFSET NOT NULL,
    CONSTRAINT putaway_reserve_pkey PRIMARY KEY (location_id),
    CONSTRAINT putaway_reserve_warehouse_id_item_id_key UNIQUE (warehouse_id, item_id),
    CONSTRAINT putaway_reserve_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT putaway_reserve_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT putaway_reserve_reserved_by_fkey FOREIGN KEY(reserved_by) REFERENCES stowmesh.app_user (id)
)
GO

-- B1 variant 3 (AI review v19 #2): putaway zones — the first active rule of the warehouse (by seq) whose every given
-- criterion fits the item (category, ABC class by picks, volume and weight of a piece) sends it to an empty place of the
-- zone; no rule fits = the suggestion as without zones
CREATE TABLE stowmesh.putaway_zone_rule (
    id INTEGER NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    seq SMALLINT NOT NULL CONSTRAINT putaway_zone_rule_seq_check CHECK (seq BETWEEN 1 AND 9999),
    zone_id INTEGER NULL,
    space_id INTEGER NULL,
    category NVARCHAR(40) NULL,
    abc NCHAR(1) NULL CONSTRAINT putaway_zone_rule_abc_check CHECK (abc IN ('A', 'B', 'C')),
    min_volume_l NUMERIC(10, 3) NULL CONSTRAINT putaway_zone_rule_min_volume_l_check CHECK (min_volume_l >= 0),
    max_volume_l NUMERIC(10, 3) NULL CONSTRAINT putaway_zone_rule_max_volume_l_check CHECK (max_volume_l >= 0),
    min_weight_kg NUMERIC(10, 3) NULL CONSTRAINT putaway_zone_rule_min_weight_kg_check CHECK (min_weight_kg >= 0),
    max_weight_kg NUMERIC(10, 3) NULL CONSTRAINT putaway_zone_rule_max_weight_kg_check CHECK (max_weight_kg >= 0),
    is_active BIT NOT NULL DEFAULT 1,
    CONSTRAINT putaway_zone_rule_pkey PRIMARY KEY (id),
    CONSTRAINT putaway_zone_rule_warehouse_id_seq_key UNIQUE (warehouse_id, seq),
    CONSTRAINT putaway_zone_rule_target_check CHECK ((zone_id IS NULL AND space_id IS NOT NULL) OR (zone_id IS NOT NULL AND space_id IS NULL)),
    CONSTRAINT putaway_zone_rule_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT putaway_zone_rule_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id)
)
GO

-- Z88: label printers of a warehouse (ZPL over TCP, address host:port, port 9100 by default)
CREATE TABLE stowmesh.printer (
    id INTEGER NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    address NVARCHAR(200) NOT NULL,
    dpi SMALLINT NOT NULL DEFAULT '203' CONSTRAINT printer_dpi_check CHECK (dpi IN (203, 300, 600)),
    is_active BIT NOT NULL DEFAULT 1,
    CONSTRAINT printer_pkey PRIMARY KEY (id),
    CONSTRAINT printer_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT printer_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
)
GO

-- Z88: label templates of a warehouse (JSON of blocks, stowmesh/label_layout.py): code = the template, kind = the data
-- it prints (parcel, item, location, tag); code = kind replaces the built-in one, other codes are further variants
-- chosen by "match" in the body (e.g. by carrier or channel) or by template_code when printing
CREATE TABLE stowmesh.label_template (
    warehouse_id SMALLINT NOT NULL,
    code NVARCHAR(30) NOT NULL,
    kind NVARCHAR(20) NOT NULL CONSTRAINT label_template_kind_check CHECK (kind IN ('parcel', 'item', 'location', 'tag')),
    body NVARCHAR(max) NOT NULL,
    updated_by INTEGER NOT NULL,
    updated_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT label_template_pkey PRIMARY KEY (warehouse_id, code),
    CONSTRAINT label_template_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT label_template_updated_by_fkey FOREIGN KEY(updated_by) REFERENCES stowmesh.app_user (id)
)
GO

-- Z88: print job - ZPL made in the step's transaction, sent to the printer after the commit (a failed one again)
CREATE TABLE stowmesh.print_job (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    printer_id INTEGER NULL,
    kind NVARCHAR(20) NOT NULL CONSTRAINT print_job_kind_check CHECK (kind IN ('parcel', 'item', 'location', 'tag', 'carrier')),
    template_code NVARCHAR(30) NULL,
    outbound_order_id BIGINT NULL,
    label_count INTEGER NOT NULL CONSTRAINT print_job_label_count_check CHECK (label_count BETWEEN 1 AND 1000),
    body NVARCHAR(max) NOT NULL,
    status NVARCHAR(10) NOT NULL DEFAULT 'queued' CONSTRAINT print_job_status_check CHECK (status IN ('queued', 'sending', 'sent', 'failed')),
    tries SMALLINT NOT NULL DEFAULT '0',
    error NVARCHAR(500) NULL,
    created_by INTEGER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    sent_at DATETIMEOFFSET NULL,
    claimed_at DATETIMEOFFSET NULL,
    claimed_by NVARCHAR(100) NULL,
    dpi INTEGER NULL,
    CONSTRAINT print_job_pkey PRIMARY KEY (id),
    CONSTRAINT print_job_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT print_job_printer_id_fkey FOREIGN KEY(printer_id) REFERENCES stowmesh.printer (id),
    CONSTRAINT print_job_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT print_job_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX print_job_status ON stowmesh.print_job (status, id)
GO

CREATE INDEX print_job_order ON stowmesh.print_job (outbound_order_id)
GO

-- Z88: a parcel code (SSCC) printed by the system from sscc_seq - the label of an order opens a parcel only of that order
CREATE TABLE stowmesh.parcel_label (
    sscc NCHAR(18) NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    outbound_order_id BIGINT NULL,
    print_job_id BIGINT NOT NULL,
    CONSTRAINT parcel_label_pkey PRIMARY KEY (sscc),
    CONSTRAINT parcel_label_print_job_id_fkey FOREIGN KEY(print_job_id) REFERENCES stowmesh.print_job (id),
    CONSTRAINT parcel_label_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id)
)
GO

CREATE INDEX parcel_label_order ON stowmesh.parcel_label (outbound_order_id)
GO

-- Z89: carriers of a warehouse (stowmesh/carriers.py): adapter = the connection (manual, test, later dpd_sk ...), config =
-- its JSON without secrets (a secret is read from the environment variable named in *_env), rules = JSON list of
-- "match" objects - the first active carrier by priority with a holding rule takes an order the ERP sent no carrier for
CREATE TABLE stowmesh.carrier (
    warehouse_id SMALLINT NOT NULL,
    code NVARCHAR(20) NOT NULL,
    name NVARCHAR(200) NOT NULL,
    adapter NVARCHAR(20) NOT NULL,
    config NVARCHAR(max) NOT NULL,
    rules NVARCHAR(max) NOT NULL,
    priority SMALLINT NOT NULL DEFAULT '100',
    label_on NVARCHAR(10) NOT NULL DEFAULT 'pack' CONSTRAINT carrier_label_on_check CHECK (label_on IN ('pack', 'manual')),
    printer_id INTEGER NULL,
    is_active BIT NOT NULL DEFAULT 1,
    CONSTRAINT carrier_pkey PRIMARY KEY (warehouse_id, code),
    CONSTRAINT carrier_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT carrier_printer_id_fkey FOREIGN KEY(printer_id) REFERENCES stowmesh.printer (id)
)
GO

-- Z89: a call to a carrier made in the step's transaction and done after the commit (create = shipment with tracking
-- numbers and labels, cancel, close_day = handover list); a failed one stays failed and the scheduler tries again
CREATE TABLE stowmesh.carrier_request (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    carrier_code NVARCHAR(20) NOT NULL,
    action NVARCHAR(10) NOT NULL CONSTRAINT carrier_request_action_check CHECK (action IN ('create', 'cancel', 'close_day')),
    outbound_order_id BIGINT NULL,
    parcels NVARCHAR(max) NOT NULL,
    status NVARCHAR(10) NOT NULL DEFAULT 'queued' CONSTRAINT carrier_request_status_check CHECK (status IN ('queued', 'sending', 'done', 'failed')),
    tries SMALLINT NOT NULL DEFAULT '0',
    error NVARCHAR(500) NULL,
    result NVARCHAR(max) NULL,
    created_by INTEGER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    done_at DATETIMEOFFSET NULL,
    claimed_at DATETIMEOFFSET NULL,
    claimed_by NVARCHAR(100) NULL,
    CONSTRAINT carrier_request_pkey PRIMARY KEY (id),
    CONSTRAINT carrier_request_carrier_fkey FOREIGN KEY(warehouse_id, carrier_code) REFERENCES stowmesh.carrier (warehouse_id, code),
    CONSTRAINT carrier_request_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT carrier_request_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX carrier_request_status ON stowmesh.carrier_request (status, id)
GO

CREATE INDEX carrier_request_order ON stowmesh.carrier_request (outbound_order_id)
GO


CREATE TABLE stowmesh.lot (
    id BIGINT NOT NULL IDENTITY(1,1),
    item_id BIGINT NOT NULL,
    inbound_line_id BIGINT NULL,
    receipt_part_id BIGINT NULL,
    erp_confirmed_at DATETIMEOFFSET NULL,
    received_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    fifo_date DATE NOT NULL DEFAULT CAST(SYSDATETIME() AS date),
    best_before DATE NULL,
    attrs NVARCHAR(max) NOT NULL DEFAULT '{}',
    damaged BIT NOT NULL DEFAULT 0,
    CONSTRAINT lot_pkey PRIMARY KEY (id),
    CONSTRAINT lot_attrs_json CHECK (ISJSON(attrs) = 1 AND LEFT(LTRIM(TRANSLATE(attrs, CHAR(9) + CHAR(10) + CHAR(13), '   ')), 1) = '{'),
    CONSTRAINT lot_id_item_id_key UNIQUE (id, item_id),
    CONSTRAINT lot_ck1 CHECK (receipt_part_id IS NULL OR inbound_line_id IS NOT NULL),
    CONSTRAINT lot_ck2 CHECK (erp_confirmed_at IS NULL OR receipt_part_id IS NOT NULL),
    CONSTRAINT lot_inbound_line_id_item_id_fkey FOREIGN KEY(inbound_line_id, item_id) REFERENCES stowmesh.inbound_line (id, item_id),
    CONSTRAINT lot_receipt_part_id_fkey FOREIGN KEY(receipt_part_id) REFERENCES stowmesh.receipt_part (id),
    CONSTRAINT lot_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id)
)
GO

CREATE INDEX lot_inbound_line ON stowmesh.lot (inbound_line_id) WHERE inbound_line_id IS NOT NULL
GO

-- receipt_part_id first: confirming a receipt part (UPDATE lot ... WHERE receipt_part_id) would otherwise scan the whole table
CREATE UNIQUE INDEX lot_part ON stowmesh.lot (receipt_part_id, inbound_line_id, best_before, damaged) WHERE receipt_part_id IS NOT NULL
GO

CREATE TABLE stowmesh.pick_rule (
    id INTEGER NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    rule_set INTEGER NOT NULL CONSTRAINT pick_rule_rule_set_check CHECK (rule_set >= 1),
    seq SMALLINT NOT NULL CONSTRAINT pick_rule_seq_check CHECK (seq >= 1),
    name NVARCHAR(100) NOT NULL,
    conditions NVARCHAR(max) NOT NULL DEFAULT '{}',
    method NVARCHAR(20) NOT NULL CONSTRAINT pick_rule_method_check CHECK (method IN ('discrete', 'cluster', 'batch')),
    params NVARCHAR(max) NOT NULL DEFAULT '{}',
    valid_from DATETIMEOFFSET NOT NULL,
    valid_to DATETIMEOFFSET NULL,
    reason NVARCHAR(500) NOT NULL,
    created_by INTEGER NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT pick_rule_pkey PRIMARY KEY (id),
    CONSTRAINT pick_rule_conditions_json CHECK (ISJSON(conditions) = 1 AND LEFT(LTRIM(TRANSLATE(conditions, CHAR(9) + CHAR(10) + CHAR(13), '   ')), 1) = '{'),
    CONSTRAINT pick_rule_params_json CHECK (ISJSON(params) = 1 AND LEFT(LTRIM(TRANSLATE(params, CHAR(9) + CHAR(10) + CHAR(13), '   ')), 1) = '{'),
    CONSTRAINT pick_rule_warehouse_id_rule_set_seq_key UNIQUE (warehouse_id, rule_set, seq),
    CONSTRAINT pick_rule_ck1 CHECK (valid_to IS NULL OR valid_to >= valid_from),
    CONSTRAINT pick_rule_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT pick_rule_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE TABLE stowmesh.pick_run (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    wave_id BIGINT NOT NULL,
    rule_id INTEGER NULL,
    method NVARCHAR(20) NOT NULL CONSTRAINT pick_run_method_check CHECK (method IN ('discrete', 'cluster', 'batch')),
    zone_id INTEGER NULL,
    space_id INTEGER NULL,
    part_no SMALLINT NULL CONSTRAINT pick_run_part_no_check CHECK (part_no >= 1),
    after_run_id BIGINT NULL,
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT pick_run_status_check CHECK (status IN ('open', 'assigned', 'in_progress', 'done', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    assigned_to INTEGER NULL,
    travel_mode NVARCHAR(100) NULL,
    slots SMALLINT NULL CONSTRAINT pick_run_slots_check CHECK (slots >= 1),
    cart_type_code NVARCHAR(20) NULL,
    cart_location_id BIGINT NULL,
    sort_location_id BIGINT NULL,
    merge_location_id BIGINT NULL,
    priority SMALLINT NOT NULL DEFAULT '50' CONSTRAINT pick_run_priority_check CHECK (priority BETWEEN 0 AND 100),
    due_at DATETIMEOFFSET NULL,
    planned_m NUMERIC(12, 1) NULL,
    planned_s NUMERIC(12, 1) NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    started_at DATETIMEOFFSET NULL,
    last_seen_at DATETIMEOFFSET NULL,
    cart_dropped_at DATETIMEOFFSET NULL,
    done_at DATETIMEOFFSET NULL,
    CONSTRAINT pick_run_pkey PRIMARY KEY (id),
    CONSTRAINT pick_run_wave_id_warehouse_id_fkey FOREIGN KEY(wave_id, warehouse_id) REFERENCES stowmesh.wave (id, warehouse_id),
    CONSTRAINT pick_run_rule_id_fkey FOREIGN KEY(rule_id) REFERENCES stowmesh.pick_rule (id),
    CONSTRAINT pick_run_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id),
    CONSTRAINT pick_run_after_run_id_fkey FOREIGN KEY(after_run_id) REFERENCES stowmesh.pick_run (id),
    CONSTRAINT pick_run_assigned_to_fkey FOREIGN KEY(assigned_to) REFERENCES stowmesh.app_user (id),
    CONSTRAINT pick_run_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT pick_run_cart_type_code_fkey FOREIGN KEY(cart_type_code) REFERENCES stowmesh.cart_type (code),
    CONSTRAINT pick_run_cart_location_id_warehouse_id_fkey FOREIGN KEY(cart_location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT pick_run_sort_location_id_warehouse_id_fkey FOREIGN KEY(sort_location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT pick_run_merge_location_id_warehouse_id_fkey FOREIGN KEY(merge_location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT pick_run_ck1 CHECK (((status IN ('done', 'cancelled')) AND (done_at IS NOT NULL)) OR (NOT (status IN ('done', 'cancelled')) AND NOT (done_at IS NOT NULL))),
    CONSTRAINT pick_run_ck2 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT pick_run_ck3 CHECK (NOT (status IN ('assigned', 'in_progress')) OR assigned_to IS NOT NULL)
)
GO

CREATE INDEX pick_run_wave ON stowmesh.pick_run (wave_id)
GO

CREATE INDEX pick_run_live ON stowmesh.pick_run (warehouse_id, status, priority DESC) WHERE status IN ('open', 'assigned', 'in_progress')
GO

CREATE INDEX pick_run_assigned ON stowmesh.pick_run (assigned_to) WHERE status IN ('assigned', 'in_progress')
GO

CREATE TABLE stowmesh.work_scope (
    id INTEGER NOT NULL IDENTITY(1,1),
    user_id INTEGER NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    zone_id INTEGER NULL,
    space_id INTEGER NULL,
    CONSTRAINT work_scope_pkey PRIMARY KEY (id),
    CONSTRAINT work_scope_ck1 CHECK (zone_id IS NOT NULL OR space_id IS NOT NULL),
    CONSTRAINT work_scope_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT work_scope_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id) ON DELETE CASCADE,
    CONSTRAINT work_scope_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT work_scope_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id)
)
GO

CREATE INDEX work_scope_user ON stowmesh.work_scope (user_id, warehouse_id)
GO

CREATE TABLE stowmesh.task (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    kind NVARCHAR(20) NOT NULL CONSTRAINT task_kind_check CHECK (kind IN ('pick', 'putaway', 'move', 'replenish', 'count', 'return')),
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT task_status_check CHECK (status IN ('open', 'assigned', 'in_progress', 'done', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    priority SMALLINT NOT NULL DEFAULT '50',
    reason NVARCHAR(500) NULL,
    item_id BIGINT NULL,
    from_location_id BIGINT NULL,
    from_parcel_id BIGINT NULL,
    to_location_id BIGINT NULL,
    qty NUMERIC(12, 3) NULL CONSTRAINT task_qty_check CHECK (qty >= 0 AND qty <= 1000000),
    qty_done NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT task_qty_done_check CHECK (qty_done >= 0 AND qty_done <= 1000000),
    outbound_order_id BIGINT NULL,
    outbound_line_id BIGINT NULL,
    inbound_line_id BIGINT NULL,
    count_id BIGINT NULL,
    assigned_to INTEGER NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    done_at DATETIMEOFFSET NULL,
    later_at DATETIMEOFFSET NULL,
    pick_run_id BIGINT NULL,
    stop_seq INTEGER NULL,
    slot_no SMALLINT NULL CONSTRAINT task_slot_no_check CHECK (slot_no >= 1),
    CONSTRAINT task_pkey PRIMARY KEY (id),
    CONSTRAINT task_ck1 CHECK (kind <> 'count' OR count_id IS NOT NULL),
    CONSTRAINT task_ck2 CHECK (kind <> 'return' OR (from_parcel_id IS NOT NULL AND outbound_order_id IS NOT NULL)),
    CONSTRAINT task_ck4 CHECK (qty IS NULL OR qty_done <= qty),
    CONSTRAINT task_ck5 CHECK (((status IN ('done', 'cancelled')) AND (done_at IS NOT NULL)) OR (NOT (status IN ('done', 'cancelled')) AND NOT (done_at IS NOT NULL))),
    CONSTRAINT task_ck6 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT task_ck7 CHECK (kind <> 'pick' OR (outbound_line_id IS NOT NULL AND outbound_order_id IS NOT NULL AND item_id IS NOT NULL)),
    CONSTRAINT task_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT task_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT task_from_location_id_fkey FOREIGN KEY(from_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT task_from_parcel_id_fkey FOREIGN KEY(from_parcel_id) REFERENCES stowmesh.parcel (id),
    CONSTRAINT task_to_location_id_fkey FOREIGN KEY(to_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT task_outbound_order_id_fkey FOREIGN KEY(outbound_order_id) REFERENCES stowmesh.outbound_order (id),
    CONSTRAINT task_outbound_line_id_outbound_order_id_fkey FOREIGN KEY(outbound_line_id, outbound_order_id) REFERENCES stowmesh.outbound_line (id, order_id),
    CONSTRAINT task_inbound_line_id_fkey FOREIGN KEY(inbound_line_id) REFERENCES stowmesh.inbound_line (id),
    CONSTRAINT task_assigned_to_fkey FOREIGN KEY(assigned_to) REFERENCES stowmesh.app_user (id),
    CONSTRAINT task_pick_run_id_fkey FOREIGN KEY(pick_run_id) REFERENCES stowmesh.pick_run (id),
    CONSTRAINT task_ck8 CHECK (pick_run_id IS NULL OR kind = 'pick')
)
GO

CREATE INDEX task_run ON stowmesh.task (pick_run_id) WHERE pick_run_id IS NOT NULL
GO

CREATE INDEX task_assigned ON stowmesh.task (assigned_to) WHERE status IN ('assigned', 'in_progress')
GO

CREATE INDEX task_open ON stowmesh.task (warehouse_id, kind, priority DESC) WHERE status IN ('open', 'assigned', 'in_progress')
GO

-- pick task = work on an order line (Z39): at most one live per line
CREATE UNIQUE INDEX task_pick_line ON stowmesh.task (outbound_line_id) WHERE kind = 'pick' AND status IN ('open', 'assigned', 'in_progress')
GO

CREATE TABLE stowmesh.stock (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    item_id BIGINT NOT NULL,
    lot_id BIGINT NOT NULL,
    location_id BIGINT NULL,
    parcel_id BIGINT NULL,
    outbound_order_id BIGINT NULL,
    tag_item_id BIGINT NULL,
    hold_code NVARCHAR(20) NULL,
    held_at DATETIMEOFFSET NULL,
    held_by INTEGER NULL,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT stock_qty_check CHECK (qty >= 0 AND qty <= 1000000),
    allocated_qty NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT stock_allocated_qty_check CHECK (allocated_qty >= 0 AND allocated_qty <= 1000000),
    move_seq BIGINT NOT NULL DEFAULT '1',
    version INTEGER NOT NULL DEFAULT '1',
    updated_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT stock_pkey PRIMARY KEY (id),
    CONSTRAINT stock_id_item_id_key UNIQUE (id, item_id),
    CONSTRAINT stock_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT stock_id_lot_id_key UNIQUE (id, lot_id),
    CONSTRAINT stock_lot_id_item_id_fkey FOREIGN KEY(lot_id, item_id) REFERENCES stowmesh.lot (id, item_id),
    CONSTRAINT stock_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_location_id_tag_item_id_fkey FOREIGN KEY(location_id, tag_item_id) REFERENCES stowmesh.location (id, tag_item_id),
    CONSTRAINT stock_parcel_id_warehouse_id_fkey FOREIGN KEY(parcel_id, warehouse_id) REFERENCES stowmesh.parcel (id, warehouse_id),
    CONSTRAINT stock_ck1 CHECK ((CASE WHEN location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN parcel_id IS NULL THEN 0 ELSE 1 END) = 1),
    CONSTRAINT stock_ck2 CHECK (allocated_qty <= qty),
    CONSTRAINT stock_ck3 CHECK (allocated_qty = 0 OR hold_code IS NULL),
    CONSTRAINT stock_ck4 CHECK (allocated_qty = 0 OR location_id IS NOT NULL),
    CONSTRAINT stock_ck5 CHECK (((hold_code IS NULL) AND (held_at IS NULL)) OR (NOT (hold_code IS NULL) AND NOT (held_at IS NULL))),
    CONSTRAINT stock_ck6 CHECK (tag_item_id IS NULL OR tag_item_id = item_id),
    CONSTRAINT stock_ck7 CHECK (outbound_order_id IS NULL OR parcel_id IS NOT NULL),
    CONSTRAINT stock_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT stock_place_key UNIQUE (location_id, parcel_id, lot_id, hold_code, outbound_order_id),
    CONSTRAINT stock_hold_code_fkey FOREIGN KEY(hold_code) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT stock_held_by_fkey FOREIGN KEY(held_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX stock_item ON stowmesh.stock (item_id) WHERE qty > 0
GO

CREATE INDEX stock_parcel ON stowmesh.stock (parcel_id) WHERE parcel_id IS NOT NULL
GO

CREATE INDEX stock_location_item ON stowmesh.stock (location_id, item_id) WHERE location_id IS NOT NULL
GO

CREATE TABLE stowmesh.allocation (
    id BIGINT NOT NULL IDENTITY(1,1),
    outbound_line_id BIGINT NOT NULL,
    order_id BIGINT NOT NULL,
    stock_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    task_id BIGINT NULL,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT allocation_qty_check CHECK (qty > 0 AND qty <= 1000000),
    picked_qty NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT allocation_picked_qty_check CHECK (picked_qty >= 0 AND picked_qty <= 1000000),
    short_qty NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT allocation_short_qty_check CHECK (short_qty >= 0 AND short_qty <= 1000000),
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT allocation_status_check CHECK (status IN ('open', 'done', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    expires_at DATETIMEOFFSET NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    created_by INTEGER NULL,
    CONSTRAINT allocation_pkey PRIMARY KEY (id),
    CONSTRAINT allocation_outbound_line_id_item_id_fkey FOREIGN KEY(outbound_line_id, item_id) REFERENCES stowmesh.outbound_line (id, item_id),
    CONSTRAINT allocation_outbound_line_id_order_id_fkey FOREIGN KEY(outbound_line_id, order_id) REFERENCES stowmesh.outbound_line (id, order_id),
    CONSTRAINT allocation_order_id_warehouse_id_fkey FOREIGN KEY(order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT allocation_stock_id_item_id_fkey FOREIGN KEY(stock_id, item_id) REFERENCES stowmesh.stock (id, item_id),
    CONSTRAINT allocation_stock_id_warehouse_id_fkey FOREIGN KEY(stock_id, warehouse_id) REFERENCES stowmesh.stock (id, warehouse_id),
    CONSTRAINT allocation_ck1 CHECK (picked_qty + short_qty <= qty),
    CONSTRAINT allocation_ck2 CHECK (status <> 'done' OR picked_qty + short_qty = qty),
    CONSTRAINT allocation_ck3 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT allocation_task_id_fkey FOREIGN KEY(task_id) REFERENCES stowmesh.task (id),
    CONSTRAINT allocation_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX allocation_age ON stowmesh.allocation (created_at) WHERE status = 'open'
GO

CREATE INDEX allocation_task ON stowmesh.allocation (task_id) WHERE task_id IS NOT NULL
GO

CREATE INDEX allocation_line ON stowmesh.allocation (outbound_line_id)
GO

CREATE INDEX allocation_stock ON stowmesh.allocation (stock_id)
GO

CREATE TABLE stowmesh.count_doc (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    kind NVARCHAR(20) NOT NULL CONSTRAINT count_doc_kind_check CHECK (kind IN ('cyclic', 'adhoc', 'short_pick', 'recount', 'pick_count')),
    status NVARCHAR(20) NOT NULL DEFAULT 'planned' CONSTRAINT count_doc_status_check CHECK (status IN ('planned', 'counting', 'closed', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    source_allocation_id BIGINT NULL,
    planned_for DATE NULL,
    created_by INTEGER NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    closed_at DATETIMEOFFSET NULL,
    CONSTRAINT count_doc_pkey PRIMARY KEY (id),
    CONSTRAINT count_doc_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT count_doc_ck1 CHECK (kind <> 'short_pick' OR source_allocation_id IS NOT NULL),
    CONSTRAINT count_doc_ck2 CHECK ((status = 'closed' AND closed_at IS NOT NULL) OR (status <> 'closed' AND closed_at IS NULL)),
    CONSTRAINT count_doc_ck3 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT count_doc_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT count_doc_source_allocation_id_fkey FOREIGN KEY(source_allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT count_doc_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE TABLE stowmesh.count_location (
    id BIGINT NOT NULL IDENTITY(1,1),
    count_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    location_kind NVARCHAR(20) NOT NULL,
    parent_id BIGINT NULL,
    scope NVARCHAR(10) NOT NULL DEFAULT 'full' CONSTRAINT count_location_scope_check CHECK (scope IN ('full', 'item')),
    item_id BIGINT NULL,
    status NVARCHAR(20) NOT NULL DEFAULT 'pending' CONSTRAINT count_location_status_check CHECK (status IN ('pending', 'counting', 'done', 'incomplete', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    started_at DATETIMEOFFSET NULL,
    counted_by INTEGER NULL,
    done_at DATETIMEOFFSET NULL,
    CONSTRAINT count_location_pkey PRIMARY KEY (id),
    CONSTRAINT count_location_ck1 CHECK ((status IN ('done', 'incomplete') AND done_at IS NOT NULL) OR (status NOT IN ('done', 'incomplete') AND done_at IS NULL)),
    CONSTRAINT count_location_ck2 CHECK ((scope = 'item' AND item_id IS NOT NULL) OR (scope <> 'item' AND item_id IS NULL)),
    CONSTRAINT count_location_ck3 CHECK ((location_kind = 'tag' AND parent_id IS NOT NULL) OR (location_kind <> 'tag' AND parent_id IS NULL)),
    CONSTRAINT count_location_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT count_location_ck5 CHECK (status IN ('pending', 'cancelled') OR started_at IS NOT NULL),
    CONSTRAINT count_location_count_id_warehouse_id_fkey FOREIGN KEY(count_id, warehouse_id) REFERENCES stowmesh.count_doc (id, warehouse_id),
    CONSTRAINT count_location_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT count_location_location_id_location_kind_fkey FOREIGN KEY(location_id, location_kind) REFERENCES stowmesh.location (id, kind),
    CONSTRAINT count_location_parent_id_fkey FOREIGN KEY(parent_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT count_location_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT count_location_counted_by_fkey FOREIGN KEY(counted_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE UNIQUE INDEX count_location_active ON stowmesh.count_location (location_id) WHERE status = 'counting'
GO

CREATE INDEX count_location_coverage ON stowmesh.count_location (location_id, done_at DESC) WHERE status = 'done'
GO

CREATE INDEX count_location_place ON stowmesh.count_location (location_id, status)
GO

CREATE INDEX count_location_doc ON stowmesh.count_location (count_id)
GO

-- with the status: SQL Server otherwise may read, and lock, every place being counted (review v22 A16)
CREATE INDEX count_location_tags ON stowmesh.count_location (parent_id, status) WHERE parent_id IS NOT NULL
GO

CREATE TABLE stowmesh.count_entry (
    id BIGINT NOT NULL IDENTITY(1,1),
    count_location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    qty_counted NUMERIC(15, 3) NOT NULL DEFAULT '0' CONSTRAINT count_entry_qty_counted_check CHECK (qty_counted >= 0),
    entries INTEGER NOT NULL DEFAULT '0' CONSTRAINT count_entry_entries_check CHECK (entries >= 0),
    edits INTEGER NOT NULL DEFAULT '0' CONSTRAINT count_entry_edits_check CHECK (edits >= 0),
    expected_qty NUMERIC(15, 3) NULL,
    expected_ver BIGINT NULL,
    first_ver BIGINT NULL,
    needs_recount BIT NOT NULL DEFAULT 0,
    entered_by INTEGER NULL,
    entered_at DATETIMEOFFSET NULL,
    check_qty NUMERIC(15, 3) NULL CONSTRAINT count_entry_check_qty_check CHECK (check_qty >= 0),
    check_by INTEGER NULL,
    outcome NVARCHAR(10) NULL CONSTRAINT count_entry_outcome_check CHECK (outcome IN ('skipped', 'uncertain')),
    recount_location_id BIGINT NULL,
    CONSTRAINT count_entry_pkey PRIMARY KEY (id),
    CONSTRAINT count_entry_count_location_id_item_id_key UNIQUE (count_location_id, item_id),
    CONSTRAINT count_entry_ck1 CHECK (entries = 0 OR (expected_qty IS NOT NULL AND expected_ver IS NOT NULL AND first_ver IS NOT NULL AND entered_by IS NOT NULL)),
    CONSTRAINT count_entry_ck2 CHECK (check_qty IS NULL OR (entries > 0 AND check_by IS NOT NULL)),
    CONSTRAINT count_entry_ck3 CHECK (outcome <> 'uncertain' OR check_qty IS NOT NULL),
    CONSTRAINT count_entry_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT count_entry_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT count_entry_entered_by_fkey FOREIGN KEY(entered_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT count_entry_check_by_fkey FOREIGN KEY(check_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT count_entry_recount_location_id_fkey FOREIGN KEY(recount_location_id) REFERENCES stowmesh.count_location (id)
)
GO

CREATE INDEX count_entry_recount ON stowmesh.count_entry (recount_location_id) WHERE recount_location_id IS NOT NULL
GO

CREATE TABLE stowmesh.count_entry_log (
    id BIGINT NOT NULL IDENTITY(1,1),
    count_entry_id BIGINT NOT NULL,
    mode NVARCHAR(10) NOT NULL CONSTRAINT count_entry_log_mode_check CHECK (mode IN ('add', 'set', 'recount', 'check', 'not_found')),
    qty NUMERIC(15, 3) NOT NULL CONSTRAINT count_entry_log_qty_check CHECK (qty >= 0),
    from_qty NUMERIC(15, 3) NOT NULL,
    to_qty NUMERIC(15, 3) NOT NULL,
    expected_qty NUMERIC(15, 3) NOT NULL,
    expected_ver BIGINT NOT NULL,
    moved_between BIT NOT NULL DEFAULT 0,
    user_id INTEGER NOT NULL,
    device_id INTEGER NULL,
    session_id BIGINT NULL,
    client_step_id UNIQUEIDENTIFIER NULL,
    entered_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT count_entry_log_pkey PRIMARY KEY (id),
    CONSTRAINT count_entry_log_count_entry_id_fkey FOREIGN KEY(count_entry_id) REFERENCES stowmesh.count_entry (id),
    CONSTRAINT count_entry_log_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT count_entry_log_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT count_entry_log_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
)
GO

CREATE INDEX count_entry_log_entry ON stowmesh.count_entry_log (count_entry_id)
GO

CREATE TABLE stowmesh.stock_difference (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    count_location_id BIGINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    expected_qty NUMERIC(15, 3) NOT NULL,
    counted_qty NUMERIC(15, 3) NOT NULL,
    delta NUMERIC(15, 3) NOT NULL CONSTRAINT stock_difference_delta_check CHECK (delta <> 0),
    edited BIT NOT NULL DEFAULT 0,
    held_qty NUMERIC(15, 3) NOT NULL DEFAULT '0' CONSTRAINT stock_difference_held_qty_check CHECK (held_qty >= 0),
    deferred_qty NUMERIC(15, 3) NOT NULL DEFAULT '0' CONSTRAINT stock_difference_deferred_qty_check CHECK (deferred_qty >= 0),
    user_id INTEGER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT stock_difference_pkey PRIMARY KEY (id),
    CONSTRAINT stock_difference_count_location_id_item_id_key UNIQUE (count_location_id, item_id),
    CONSTRAINT stock_difference_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT stock_difference_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_difference_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_difference_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX stock_difference_item ON stowmesh.stock_difference (item_id, created_at)
GO

CREATE TABLE stowmesh.replan_request (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    allocation_id BIGINT NULL,
    writeoff_qty NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT replan_request_writeoff_qty_check CHECK (writeoff_qty >= 0 AND writeoff_qty <= 1000000),
    qty NUMERIC(12, 3) NULL CONSTRAINT replan_request_qty_check CHECK (qty > 0 AND qty <= 1000000),
    for_allocation_id BIGINT NULL,
    reason NVARCHAR(20) NOT NULL CONSTRAINT replan_request_reason_check CHECK (reason IN ('count_shortage', 'reserved_by_other', 'not_found', 'tag_moved', 'expired')),
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT replan_request_status_check CHECK (status IN ('open', 'done', 'cancelled')),
    cancel_reason NVARCHAR(500) NULL,
    count_id BIGINT NULL,
    created_by INTEGER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    done_at DATETIMEOFFSET NULL,
    CONSTRAINT replan_request_pkey PRIMARY KEY (id),
    CONSTRAINT replan_request_ck1 CHECK ((status = 'open' AND done_at IS NULL) OR (status <> 'open' AND done_at IS NOT NULL)),
    CONSTRAINT replan_request_ck2 CHECK (reason <> 'count_shortage' OR (writeoff_qty > 0 AND count_id IS NOT NULL)),
    CONSTRAINT replan_request_ck3 CHECK (reason NOT IN ('reserved_by_other', 'not_found', 'tag_moved', 'expired') OR allocation_id IS NOT NULL),
    CONSTRAINT replan_request_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT replan_request_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT replan_request_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT replan_request_allocation_id_fkey FOREIGN KEY(allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT replan_request_for_allocation_id_fkey FOREIGN KEY(for_allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT replan_request_count_id_fkey FOREIGN KEY(count_id) REFERENCES stowmesh.count_doc (id),
    CONSTRAINT replan_request_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX replan_request_open ON stowmesh.replan_request (location_id, item_id) WHERE status = 'open'
GO

CREATE TABLE stowmesh.stock_check (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    reason NVARCHAR(20) NOT NULL CONSTRAINT stock_check_reason_check CHECK (reason IN ('not_found', 'incomplete_count')),
    status NVARCHAR(20) NOT NULL DEFAULT 'open' CONSTRAINT stock_check_status_check CHECK (status IN ('open', 'closed')),
    result NVARCHAR(20) NULL CONSTRAINT stock_check_result_check CHECK (result IN ('difference', 'was_there', 'superseded')),
    opened_by INTEGER NOT NULL,
    opened_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    count_location_id BIGINT NULL,
    closed_at DATETIMEOFFSET NULL,
    CONSTRAINT stock_check_pkey PRIMARY KEY (id),
    CONSTRAINT stock_check_ck1 CHECK ((status = 'closed' AND closed_at IS NOT NULL AND result IS NOT NULL) OR (status <> 'closed' AND NOT (closed_at IS NOT NULL AND result IS NOT NULL))),
    CONSTRAINT stock_check_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_check_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_check_opened_by_fkey FOREIGN KEY(opened_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT stock_check_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id)
)
GO

CREATE UNIQUE INDEX stock_check_open ON stowmesh.stock_check (location_id, item_id, reason) WHERE status = 'open'
GO

CREATE TABLE stowmesh.stock_signal (
    id BIGINT NOT NULL IDENTITY(1,1),
    occurred_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NULL,
    kind NVARCHAR(30) NOT NULL CONSTRAINT stock_signal_kind_check CHECK (kind IN ('pick_short', 'not_found', 'later_repeated', 'empty_denied', 'low_qty_mismatch', 'found_here', 'inactive_tag_scan', 'wrong_item_scan', 'other_location_pick', 'manual_entry', 'count_difference', 'incomplete_count', 'side_effect')),
    weight NUMERIC(6, 2) NOT NULL CONSTRAINT stock_signal_weight_check CHECK (weight > 0),
    user_id INTEGER NULL,
    device_id INTEGER NULL,
    count_location_id BIGINT NULL,
    client_step_id UNIQUEIDENTIFIER NULL,
    note NVARCHAR(500) NULL,
    CONSTRAINT stock_signal_pkey PRIMARY KEY (id),
    CONSTRAINT stock_signal_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_signal_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_signal_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT stock_signal_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT stock_signal_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id)
)
GO

CREATE INDEX stock_signal_location ON stowmesh.stock_signal (location_id, item_id, occurred_at)
GO

CREATE INDEX stock_signal_time ON stowmesh.stock_signal (warehouse_id, occurred_at)
GO

CREATE TABLE stowmesh.tag_move (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    tag_id BIGINT NOT NULL,
    from_parent_id BIGINT NOT NULL,
    to_parent_id BIGINT NOT NULL,
    count_location_id BIGINT NULL,
    reason NVARCHAR(500) NULL,
    user_id INTEGER NOT NULL,
    device_id INTEGER NULL,
    session_id BIGINT NULL,
    client_step_id UNIQUEIDENTIFIER NULL,
    moved_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT tag_move_pkey PRIMARY KEY (id),
    CONSTRAINT tag_move_ck1 CHECK (from_parent_id <> to_parent_id),
    CONSTRAINT tag_move_tag_id_warehouse_id_fkey FOREIGN KEY(tag_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_move_from_parent_id_warehouse_id_fkey FOREIGN KEY(from_parent_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_move_to_parent_id_warehouse_id_fkey FOREIGN KEY(to_parent_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_move_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT tag_move_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT tag_move_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT tag_move_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
)
GO

CREATE INDEX tag_move_tag ON stowmesh.tag_move (tag_id, moved_at)
GO

CREATE INDEX tag_move_from ON stowmesh.tag_move (from_parent_id, moved_at)
GO

CREATE TABLE stowmesh.loan (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    loan_no NVARCHAR(40) NOT NULL,
    borrower_id INTEGER NOT NULL,
    item_id BIGINT NOT NULL,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT loan_qty_check CHECK (qty > 0),
    returned_qty NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT loan_returned_qty_check CHECK (returned_qty >= 0),
    lost_qty NUMERIC(12, 3) NOT NULL DEFAULT '0' CONSTRAINT loan_lost_qty_check CHECK (lost_qty >= 0),
    from_location_id BIGINT NOT NULL,
    due_on DATE NULL,
    status NVARCHAR(10) NOT NULL CONSTRAINT loan_status_check CHECK (status IN ('open', 'closed')),
    note NVARCHAR(500) NULL,
    created_by INTEGER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    closed_at DATETIMEOFFSET NULL,
    CONSTRAINT loan_pkey PRIMARY KEY (id),
    CONSTRAINT loan_loan_no_key UNIQUE (loan_no),
    CONSTRAINT loan_ck1 CHECK (returned_qty + lost_qty <= qty),
    CONSTRAINT loan_ck2 CHECK ((status = 'closed' AND closed_at IS NOT NULL AND returned_qty + lost_qty = qty)
                               OR (status = 'open' AND closed_at IS NULL AND returned_qty + lost_qty < qty)),
    CONSTRAINT loan_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT loan_borrower_id_fkey FOREIGN KEY(borrower_id) REFERENCES stowmesh.borrower (id),
    CONSTRAINT loan_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT loan_from_location_id_fkey FOREIGN KEY(from_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT loan_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX loan_open_borrower ON stowmesh.loan (borrower_id, due_on) WHERE status = 'open'
GO

CREATE INDEX loan_open_item ON stowmesh.loan (item_id, warehouse_id) WHERE status = 'open'
GO

CREATE INDEX loan_borrower ON stowmesh.loan (borrower_id, created_at)
GO

CREATE TABLE stowmesh.stock_issue (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    issue_no NVARCHAR(40) NOT NULL,
    reason_code NVARCHAR(20) NOT NULL,
    owner_id SMALLINT NOT NULL,
    erp_system_id SMALLINT NULL,
    recipient NVARCHAR(200) NULL,
    note NVARCHAR(500) NULL,
    loan_id BIGINT NULL,
    project_id INTEGER NULL,
    created_by INTEGER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT stock_issue_pkey PRIMARY KEY (id),
    CONSTRAINT stock_issue_loan_id_fkey FOREIGN KEY(loan_id) REFERENCES stowmesh.loan (id),
    CONSTRAINT stock_issue_project_id_fkey FOREIGN KEY(project_id) REFERENCES stowmesh.project (id),
    CONSTRAINT stock_issue_issue_no_key UNIQUE (issue_no),
    CONSTRAINT stock_issue_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT stock_issue_reason_code_fkey FOREIGN KEY(reason_code) REFERENCES stowmesh.issue_reason (code),
    CONSTRAINT stock_issue_owner_id_fkey FOREIGN KEY(owner_id) REFERENCES stowmesh.owner (id),
    CONSTRAINT stock_issue_erp_system_id_owner_id_fkey FOREIGN KEY(erp_system_id, owner_id) REFERENCES stowmesh.erp_system (id, owner_id),
    CONSTRAINT stock_issue_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX stock_issue_created ON stowmesh.stock_issue (warehouse_id, created_at)
GO

CREATE INDEX stock_issue_project ON stowmesh.stock_issue (project_id, created_at) WHERE project_id IS NOT NULL
GO

-- Z82: tag issued still in the original system (import_issued_tags) — if goods with it turn up again, it can be returned
CREATE TABLE stowmesh.tag_issued (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    code NVARCHAR(20) NOT NULL,
    item_id BIGINT NOT NULL,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT tag_issued_qty_check CHECK (qty > 0),
    issued_on DATE NOT NULL,
    issued_to NVARCHAR(200) NULL,
    source NVARCHAR(40) NOT NULL,
    imported_by INTEGER NOT NULL,
    imported_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    CONSTRAINT tag_issued_pkey PRIMARY KEY (id),
    CONSTRAINT tag_issued_code_key UNIQUE (code),
    CONSTRAINT tag_issued_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT tag_issued_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT tag_issued_imported_by_fkey FOREIGN KEY(imported_by) REFERENCES stowmesh.app_user (id)
)
GO

-- Z82: return of an issued tag (tag_return) — an issue from the original system (tag_issued_id) or from Stowmesh
-- (issue_id); cancelling (cancel_tag_return) takes the stock away again, the row stays with the columns cancelled_*
CREATE TABLE stowmesh.tag_return (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    tag_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    lot_id BIGINT NOT NULL,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT tag_return_qty_check CHECK (qty > 0),
    tag_issued_id BIGINT NULL,
    issue_id BIGINT NULL,
    to_location_id BIGINT NOT NULL,
    user_id INTEGER NOT NULL,
    device_id INTEGER NULL,
    session_id BIGINT NULL,
    client_step_id UNIQUEIDENTIFIER NULL,
    returned_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    cancelled_by INTEGER NULL,
    cancelled_at DATETIMEOFFSET NULL,
    CONSTRAINT tag_return_pkey PRIMARY KEY (id),
    CONSTRAINT tag_return_ck1 CHECK ((tag_issued_id IS NULL AND issue_id IS NOT NULL) OR (tag_issued_id IS NOT NULL AND issue_id IS NULL)),
    CONSTRAINT tag_return_ck2 CHECK ((cancelled_at IS NULL AND cancelled_by IS NULL) OR (cancelled_at IS NOT NULL AND cancelled_by IS NOT NULL)),
    CONSTRAINT tag_return_tag_id_warehouse_id_fkey FOREIGN KEY(tag_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_return_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT tag_return_lot_id_item_id_fkey FOREIGN KEY(lot_id, item_id) REFERENCES stowmesh.lot (id, item_id),
    CONSTRAINT tag_return_tag_issued_id_fkey FOREIGN KEY(tag_issued_id) REFERENCES stowmesh.tag_issued (id),
    CONSTRAINT tag_return_issue_id_fkey FOREIGN KEY(issue_id) REFERENCES stowmesh.stock_issue (id),
    CONSTRAINT tag_return_to_location_id_fkey FOREIGN KEY(to_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT tag_return_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT tag_return_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT tag_return_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id),
    CONSTRAINT tag_return_cancelled_by_fkey FOREIGN KEY(cancelled_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE INDEX tag_return_tag ON stowmesh.tag_return (tag_id, returned_at)
GO

CREATE INDEX tag_return_time ON stowmesh.tag_return (warehouse_id, returned_at)
GO

CREATE TABLE stowmesh.difference_batch (
    id BIGINT NOT NULL IDENTITY(1,1),
    warehouse_id SMALLINT NOT NULL,
    erp_system_id SMALLINT NOT NULL,
    status NVARCHAR(10) NOT NULL CONSTRAINT difference_batch_status_check CHECK (status IN ('draft', 'confirmed', 'cancelled')),
    note NVARCHAR(500) NULL,
    cancel_reason NVARCHAR(500) NULL,
    created_by INTEGER NOT NULL,
    created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    confirmed_by INTEGER NULL,
    confirmed_at DATETIMEOFFSET NULL,
    CONSTRAINT difference_batch_pkey PRIMARY KEY (id),
    CONSTRAINT difference_batch_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT difference_batch_ck2 CHECK ((status = 'confirmed' AND confirmed_at IS NOT NULL AND confirmed_by IS NOT NULL)
                                           OR (status <> 'confirmed' AND confirmed_at IS NULL AND confirmed_by IS NULL)),
    CONSTRAINT difference_batch_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT difference_batch_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT difference_batch_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT difference_batch_confirmed_by_fkey FOREIGN KEY(confirmed_by) REFERENCES stowmesh.app_user (id)
)
GO

CREATE UNIQUE INDEX difference_batch_draft ON stowmesh.difference_batch (warehouse_id, erp_system_id) WHERE status = 'draft'
GO

CREATE TABLE stowmesh.difference_batch_line (
    batch_id BIGINT NOT NULL,
    stock_difference_id BIGINT NOT NULL,
    category NVARCHAR(20) NULL,
    CONSTRAINT difference_batch_line_pkey PRIMARY KEY (batch_id, stock_difference_id),
    CONSTRAINT difference_batch_line_stock_difference_id_key UNIQUE (stock_difference_id),
    CONSTRAINT difference_batch_line_batch_id_fkey FOREIGN KEY(batch_id) REFERENCES stowmesh.difference_batch (id),
    CONSTRAINT difference_batch_line_stock_difference_id_fkey FOREIGN KEY(stock_difference_id) REFERENCES stowmesh.stock_difference (id)
)
GO

CREATE TABLE stowmesh.stock_movement (
    id BIGINT NOT NULL IDENTITY(1,1),
    occurred_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    warehouse_id SMALLINT NOT NULL,
    kind NVARCHAR(20) NOT NULL CONSTRAINT stock_movement_kind_check CHECK (kind IN ('receipt', 'unreceive', 'putaway', 'move', 'tag', 'pick', 'unpick', 'ship', 'count', 'hold', 'release', 'return', 'opening', 'issue', 'lend', 'lend_return', 'tag_return')),
    item_id BIGINT NOT NULL,
    lot_id BIGINT NOT NULL,
    stock_from_id BIGINT NULL,
    stock_to_id BIGINT NULL,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT stock_movement_qty_check CHECK (qty > 0 AND qty <= 1000000),
    from_location_id BIGINT NULL,
    from_parcel_id BIGINT NULL,
    to_location_id BIGINT NULL,
    to_parcel_id BIGINT NULL,
    from_hold NVARCHAR(20) NULL,
    to_hold NVARCHAR(20) NULL,
    reason_code NVARCHAR(20) NULL,
    outbound_line_id BIGINT NULL,
    allocation_id BIGINT NULL,
    inbound_line_id BIGINT NULL,
    receipt_part_id BIGINT NULL,
    task_id BIGINT NULL,
    count_id BIGINT NULL,
    migration_id BIGINT NULL,
    issue_id BIGINT NULL,
    loan_id BIGINT NULL,
    unit_price NUMERIC(14, 4) NULL,
    currency NCHAR(3) NULL,
    entry_method NVARCHAR(10) NOT NULL DEFAULT 'scan' CONSTRAINT stock_movement_entry_method_check CHECK (entry_method IN ('scan', 'manual')),
    user_id INTEGER NOT NULL,
    device_id INTEGER NULL,
    session_id BIGINT NULL,
    client_step_id UNIQUEIDENTIFIER NULL,
    client_time DATETIMEOFFSET NULL,
    CONSTRAINT stock_movement_pkey PRIMARY KEY (id, occurred_at),
    CONSTRAINT stock_movement_lot_id_item_id_fkey FOREIGN KEY(lot_id, item_id) REFERENCES stowmesh.lot (id, item_id),
    CONSTRAINT stock_movement_stock_from_id_lot_id_fkey FOREIGN KEY(stock_from_id, lot_id) REFERENCES stowmesh.stock (id, lot_id),
    CONSTRAINT stock_movement_stock_to_id_lot_id_fkey FOREIGN KEY(stock_to_id, lot_id) REFERENCES stowmesh.stock (id, lot_id),
    CONSTRAINT stock_movement_ck1 CHECK ((CASE WHEN from_location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN from_parcel_id IS NULL THEN 0 ELSE 1 END) <= 1),
    CONSTRAINT stock_movement_ck2 CHECK ((CASE WHEN to_location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN to_parcel_id IS NULL THEN 0 ELSE 1 END) <= 1),
    CONSTRAINT stock_movement_ck3 CHECK ((CASE WHEN from_location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN from_parcel_id IS NULL THEN 0 ELSE 1 END + CASE WHEN to_location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN to_parcel_id IS NULL THEN 0 ELSE 1 END) >= 1),
    CONSTRAINT stock_movement_ck4 CHECK ((CASE WHEN stock_from_id IS NULL THEN 0 ELSE 1 END + CASE WHEN stock_to_id IS NULL THEN 0 ELSE 1 END) >= 1),
    CONSTRAINT stock_movement_ck5 CHECK (kind <> 'pick' OR (from_location_id IS NOT NULL AND to_parcel_id IS NOT NULL AND allocation_id IS NOT NULL)),
    CONSTRAINT stock_movement_ck6 CHECK (kind <> 'unpick' OR (from_parcel_id IS NOT NULL AND to_location_id IS NOT NULL AND outbound_line_id IS NOT NULL)),
    CONSTRAINT stock_movement_ck7 CHECK (kind <> 'ship' OR (from_parcel_id IS NOT NULL AND to_location_id IS NULL AND to_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck8 CHECK (kind <> 'receipt' OR (inbound_line_id IS NOT NULL AND receipt_part_id IS NOT NULL AND from_location_id IS NULL AND from_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck9 CHECK (kind <> 'opening' OR (migration_id IS NOT NULL AND from_parcel_id IS NULL AND (from_location_id IS NULL OR (to_location_id IS NULL AND to_parcel_id IS NULL)))),
    CONSTRAINT stock_movement_ck10 CHECK (kind <> 'count' OR count_id IS NOT NULL),
    CONSTRAINT stock_movement_ck11 CHECK (kind <> 'unreceive' OR (inbound_line_id IS NOT NULL AND receipt_part_id IS NOT NULL AND from_location_id IS NOT NULL AND to_location_id IS NULL AND to_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck12 CHECK (kind NOT IN ('hold', 'release') OR NOT (from_hold = to_hold OR (from_hold IS NULL AND to_hold IS NULL))),
    CONSTRAINT stock_movement_ck13 CHECK ((kind = 'issue' AND issue_id IS NOT NULL) OR (kind <> 'issue' AND issue_id IS NULL)),
    CONSTRAINT stock_movement_ck14 CHECK (kind <> 'issue' OR (from_location_id IS NOT NULL AND to_location_id IS NULL AND to_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck15 CHECK (loan_id IS NULL OR kind IN ('lend', 'lend_return', 'issue')),
    CONSTRAINT stock_movement_ck16 CHECK (kind NOT IN ('lend', 'lend_return') OR (loan_id IS NOT NULL AND from_location_id IS NOT NULL AND to_location_id IS NOT NULL)),
    CONSTRAINT stock_movement_ck17 CHECK (unit_price IS NULL OR (kind = 'issue' AND unit_price >= 0)),
    CONSTRAINT stock_movement_ck18 CHECK ((unit_price IS NULL AND currency IS NULL) OR (unit_price IS NOT NULL AND currency IS NOT NULL)),
    CONSTRAINT stock_movement_ck19 CHECK (kind <> 'tag_return' OR (from_parcel_id IS NULL AND to_parcel_id IS NULL AND ((from_location_id IS NULL AND to_location_id IS NOT NULL) OR (from_location_id IS NOT NULL AND to_location_id IS NULL)))),
    CONSTRAINT stock_movement_issue_id_fkey FOREIGN KEY(issue_id) REFERENCES stowmesh.stock_issue (id),
    CONSTRAINT stock_movement_loan_id_fkey FOREIGN KEY(loan_id) REFERENCES stowmesh.loan (id),
    CONSTRAINT stock_movement_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT stock_movement_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_movement_from_location_id_fkey FOREIGN KEY(from_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT stock_movement_from_parcel_id_fkey FOREIGN KEY(from_parcel_id) REFERENCES stowmesh.parcel (id),
    CONSTRAINT stock_movement_to_location_id_fkey FOREIGN KEY(to_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT stock_movement_to_parcel_id_fkey FOREIGN KEY(to_parcel_id) REFERENCES stowmesh.parcel (id),
    CONSTRAINT stock_movement_from_hold_fkey FOREIGN KEY(from_hold) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT stock_movement_to_hold_fkey FOREIGN KEY(to_hold) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT stock_movement_outbound_line_id_fkey FOREIGN KEY(outbound_line_id) REFERENCES stowmesh.outbound_line (id),
    CONSTRAINT stock_movement_allocation_id_fkey FOREIGN KEY(allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT stock_movement_inbound_line_id_fkey FOREIGN KEY(inbound_line_id) REFERENCES stowmesh.inbound_line (id),
    CONSTRAINT stock_movement_receipt_part_id_fkey FOREIGN KEY(receipt_part_id) REFERENCES stowmesh.receipt_part (id),
    CONSTRAINT stock_movement_task_id_fkey FOREIGN KEY(task_id) REFERENCES stowmesh.task (id),
    CONSTRAINT stock_movement_count_id_fkey FOREIGN KEY(count_id) REFERENCES stowmesh.count_doc (id),
    CONSTRAINT stock_movement_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT stock_movement_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT stock_movement_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
)
GO

CREATE INDEX stock_movement_stock_from ON stowmesh.stock_movement (stock_from_id) WHERE stock_from_id IS NOT NULL
GO

CREATE INDEX stock_movement_step ON stowmesh.stock_movement (client_step_id) WHERE client_step_id IS NOT NULL
GO

CREATE INDEX stock_movement_stock_to ON stowmesh.stock_movement (stock_to_id) WHERE stock_to_id IS NOT NULL
GO

CREATE INDEX stock_movement_issue ON stowmesh.stock_movement (issue_id) WHERE issue_id IS NOT NULL
GO

CREATE INDEX stock_movement_loan ON stowmesh.stock_movement (loan_id) WHERE loan_id IS NOT NULL
GO

CREATE INDEX stock_movement_line ON stowmesh.stock_movement (outbound_line_id) WHERE outbound_line_id IS NOT NULL
GO

CREATE INDEX stock_movement_item ON stowmesh.stock_movement (item_id, occurred_at)
GO

CREATE INDEX stock_movement_from_loc ON stowmesh.stock_movement (from_location_id, occurred_at) WHERE from_location_id IS NOT NULL
GO

CREATE INDEX stock_movement_user_pick ON stowmesh.stock_movement (user_id, occurred_at) INCLUDE (item_id, from_location_id) WHERE kind = 'pick'
GO

CREATE INDEX stock_movement_to_loc ON stowmesh.stock_movement (to_location_id, occurred_at) WHERE to_location_id IS NOT NULL
GO

CREATE INDEX stock_movement_part ON stowmesh.stock_movement (receipt_part_id) WHERE receipt_part_id IS NOT NULL
GO

ALTER TABLE stowmesh.task ADD CONSTRAINT task_count_id_fkey FOREIGN KEY(count_id) REFERENCES stowmesh.count_doc (id)
GO

CREATE TRIGGER stowmesh.stock_movement_immutable ON stowmesh.stock_movement INSTEAD OF UPDATE, DELETE AS
BEGIN
    SET NOCOUNT ON;
    THROW 50001, N'stock_movement is an immutable table (INSERT only)', 1;
END
GO

CREATE TRIGGER stowmesh.status_history_immutable ON stowmesh.status_history INSTEAD OF UPDATE, DELETE AS
BEGIN
    SET NOCOUNT ON;
    THROW 50001, N'status_history is an immutable table (INSERT only)', 1;
END
GO

CREATE VIEW stowmesh.item_stock AS
SELECT s.item_id, s.warehouse_id,
       SUM(CASE WHEN s.location_id IS NOT NULL THEN s.qty END)                                   AS on_hand,
       SUM(s.allocated_qty)                                                                       AS allocated,
       SUM(CASE WHEN s.location_id IS NOT NULL AND s.hold_code IS NULL
                 AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL)
                THEN s.qty - s.allocated_qty END)                                                 AS available,
       SUM(CASE WHEN s.location_id IS NOT NULL AND lt.receipt_part_id IS NOT NULL
                 AND lt.erp_confirmed_at IS NULL THEN s.qty END)                                  AS erp_pending,
       SUM(CASE WHEN s.hold_code IS NOT NULL THEN s.qty END)                                      AS held,
       MIN(s.held_at)                                                                             AS oldest_hold,
       SUM(CASE WHEN s.parcel_id IS NOT NULL THEN s.qty END)                                      AS in_parcels
  FROM stowmesh.stock s
  JOIN stowmesh.lot lt ON lt.id = s.lot_id
 WHERE s.qty > 0  -- empty rows (Z13) add nothing, the condition turns on the index stock_item
 GROUP BY s.item_id, s.warehouse_id
GO

CREATE VIEW stowmesh.location_effective AS
SELECT l.id, l.warehouse_id, l.code, l.kind,
       COALESCE(p.id, l.id)             AS effective_id,
       COALESCE(p.code, l.code)         AS effective_code,
       COALESCE(p.kind, l.kind)         AS effective_kind,
       COALESCE(p.zone_id, l.zone_id)   AS zone_id,
       COALESCE(p.walk_seq, l.walk_seq) AS walk_seq,
       COALESCE(p.space_id, l.space_id) AS space_id,
       CASE WHEN l.is_active = 1 AND COALESCE(p.is_active, 1) = 1 THEN 1 ELSE 0 END AS is_active
  FROM stowmesh.location l
  LEFT JOIN stowmesh.location p ON p.id = l.parent_id
GO

CREATE VIEW stowmesh.parcel_summary AS
SELECT p.id AS parcel_id, p.sscc, p.outbound_order_id, p.shipment_id, p.status,
       COALESCE(SUM(s.qty), 0)                                         AS units,
       COALESCE(pt.tare_kg, 0) + COALESCE(SUM(s.qty * i.weight_kg), 0) AS weight_kg
  FROM stowmesh.parcel p
  LEFT JOIN stowmesh.parcel_type pt ON pt.code = p.parcel_type_code
  LEFT JOIN stowmesh.stock s ON s.parcel_id = p.id
  LEFT JOIN stowmesh.item  i ON i.id = s.item_id
 GROUP BY p.id, p.sscc, p.outbound_order_id, p.shipment_id, p.status, pt.tare_kg
GO

CREATE VIEW stowmesh.outbound_order_progress AS
SELECT l.order_id,
       COUNT(*)              AS line_count,
       SUM(l.qty_ordered)    AS qty_ordered,
       SUM(l.qty_allocated)  AS qty_allocated,
       SUM(l.qty_picked)     AS qty_picked,
       SUM(l.qty_short)      AS qty_short,
       ROUND(100 * SUM(l.qty_picked) / SUM(l.qty_ordered), 1) AS fill_pct
  FROM stowmesh.outbound_line l
 WHERE l.status NOT IN ('cancelled', 'error')
 GROUP BY l.order_id
GO

CREATE VIEW stowmesh.location_last_count AS
SELECT loc.id AS location_id, loc.code, MAX(cl.done_at) AS last_counted_at
  FROM stowmesh.location loc
  LEFT JOIN stowmesh.count_location cl ON cl.location_id = loc.id AND cl.status = 'done' AND cl.scope = 'full'
 WHERE loc.kind <> 'tag'
 GROUP BY loc.id, loc.code
GO

IF DATABASE_PRINCIPAL_ID('stowmesh_app') IS NULL CREATE ROLE stowmesh_app
GO

IF DATABASE_PRINCIPAL_ID('stowmesh_read') IS NULL CREATE ROLE stowmesh_read
GO

GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::stowmesh TO stowmesh_app
GO

-- the check of the schema at the start reads the text of the constraints
GRANT VIEW DEFINITION ON SCHEMA::stowmesh TO stowmesh_app
GO

DENY UPDATE, DELETE ON stowmesh.stock_movement TO stowmesh_app
GO

DENY UPDATE, DELETE ON stowmesh.status_history TO stowmesh_app
GO

DENY UPDATE, DELETE ON stowmesh.count_entry_log TO stowmesh_app
GO

DENY UPDATE, DELETE ON stowmesh.stock_difference TO stowmesh_app
GO

DENY UPDATE, DELETE ON stowmesh.stock_signal TO stowmesh_app
GO

DENY UPDATE, DELETE ON stowmesh.tag_move TO stowmesh_app
GO

DENY DELETE ON stowmesh.allocation TO stowmesh_app
GO

DENY INSERT, UPDATE, DELETE ON stowmesh.status_transition TO stowmesh_app
GO

GRANT SELECT ON SCHEMA::stowmesh TO stowmesh_read
GO

-- The read-only account does not see hashes of PINs and tokens nor codes of personal cards.
DENY SELECT (pin_hash, badge) ON stowmesh.app_user TO stowmesh_read
GO

DENY SELECT (token_hash) ON stowmesh.api_token TO stowmesh_read
GO

INSERT INTO stowmesh.status_transition (entity, from_status, to_status) VALUES
  (N'outbound_order', N'*', N'new'),
  (N'outbound_order', N'new', N'allocated'),
  (N'outbound_order', N'new', N'short'),
  (N'outbound_order', N'short', N'allocated'),
  (N'outbound_order', N'allocated', N'short'),
  (N'outbound_order', N'allocated', N'released'),
  (N'outbound_order', N'short', N'released'),
  (N'outbound_order', N'released', N'allocated'),
  (N'outbound_order', N'released', N'picking'),
  (N'outbound_order', N'picking', N'picked'),
  (N'outbound_order', N'picked', N'packed'),
  (N'outbound_order', N'packed', N'confirmed'),
  (N'outbound_order', N'confirmed', N'shipped'),
  (N'outbound_order', N'new', N'cancelled'),
  (N'outbound_order', N'short', N'cancelled'),
  (N'outbound_order', N'allocated', N'cancelled'),
  (N'outbound_order', N'released', N'cancelled'),
  (N'outbound_order', N'picking', N'cancel_pending'),
  (N'outbound_order', N'picked', N'cancel_pending'),
  (N'outbound_order', N'packed', N'cancel_pending'),
  (N'outbound_order', N'cancel_pending', N'cancelled'),
  (N'outbound_line', N'*', N'open'),
  (N'outbound_line', N'*', N'error'),
  (N'outbound_line', N'open', N'allocated'),
  (N'outbound_line', N'open', N'short'),
  (N'outbound_line', N'allocated', N'short'),
  (N'outbound_line', N'short', N'allocated'),
  (N'outbound_line', N'allocated', N'open'),
  (N'outbound_line', N'allocated', N'picked'),
  (N'outbound_line', N'short', N'picked'),
  (N'outbound_line', N'error', N'open'),
  (N'outbound_line', N'open', N'cancelled'),
  (N'outbound_line', N'allocated', N'cancelled'),
  (N'outbound_line', N'short', N'cancelled'),
  (N'outbound_line', N'error', N'cancelled'),
  (N'outbound_line', N'picked', N'cancelled'),
  (N'allocation', N'*', N'open'),
  (N'allocation', N'open', N'done'),
  (N'allocation', N'open', N'cancelled'),
  (N'loan', N'*', N'open'),
  (N'loan', N'open', N'closed'),
  (N'difference_batch', N'*', N'draft'),
  (N'difference_batch', N'draft', N'confirmed'),
  (N'difference_batch', N'draft', N'cancelled'),
  (N'inbound_order', N'*', N'expected'),
  (N'inbound_order', N'expected', N'receiving'),
  (N'inbound_order', N'receiving', N'received'),
  (N'inbound_order', N'received', N'receiving'),
  (N'inbound_order', N'received', N'closed'),
  (N'inbound_order', N'closed', N'receiving'),
  (N'inbound_order', N'expected', N'cancelled'),
  (N'inbound_line', N'*', N'open'),
  (N'inbound_line', N'*', N'error'),
  (N'inbound_line', N'open', N'partial'),
  (N'inbound_line', N'open', N'complete'),
  (N'inbound_line', N'partial', N'complete'),
  (N'inbound_line', N'partial', N'open'),
  (N'inbound_line', N'complete', N'partial'),
  (N'inbound_line', N'complete', N'open'),
  (N'inbound_line', N'error', N'open'),
  (N'inbound_line', N'open', N'cancelled'),
  (N'inbound_line', N'error', N'cancelled'),
  (N'receipt_part', N'*', N'open'),
  (N'receipt_part', N'open', N'queued'),
  (N'receipt_part', N'queued', N'confirmed'),
  (N'receipt_part', N'queued', N'rejected'),
  (N'receipt_part', N'rejected', N'queued'),
  (N'receipt_part', N'rejected', N'confirmed'),
  (N'wave', N'*', N'open'),
  (N'wave', N'open', N'released'),
  (N'wave', N'released', N'open'),
  (N'wave', N'released', N'picking'),
  (N'wave', N'released', N'done'),
  (N'wave', N'picking', N'done'),
  (N'wave', N'open', N'cancelled'),
  (N'wave', N'released', N'cancelled'),
  (N'pick_run', N'*', N'open'),
  (N'pick_run', N'open', N'assigned'),
  (N'pick_run', N'assigned', N'open'),
  (N'pick_run', N'open', N'in_progress'),
  (N'pick_run', N'assigned', N'in_progress'),
  (N'pick_run', N'in_progress', N'open'),
  (N'pick_run', N'in_progress', N'done'),
  (N'pick_run', N'open', N'done'),
  (N'pick_run', N'assigned', N'done'),
  (N'pick_run', N'open', N'cancelled'),
  (N'pick_run', N'assigned', N'cancelled'),
  (N'pick_run', N'in_progress', N'cancelled'),
  (N'count_doc', N'*', N'planned'),
  (N'count_doc', N'planned', N'counting'),
  (N'count_doc', N'counting', N'closed'),
  (N'count_doc', N'planned', N'cancelled'),
  (N'count_doc', N'counting', N'cancelled'),
  (N'count_location', N'*', N'pending'),
  (N'count_location', N'*', N'counting'),
  (N'count_location', N'pending', N'counting'),
  (N'count_location', N'counting', N'done'),
  (N'count_location', N'counting', N'incomplete'),
  (N'count_location', N'pending', N'cancelled'),
  (N'count_location', N'counting', N'cancelled'),
  (N'replan_request', N'*', N'open'),
  (N'replan_request', N'open', N'done'),
  (N'replan_request', N'open', N'cancelled'),
  (N'parcel', N'*', N'open'),
  (N'parcel', N'open', N'closed'),
  (N'parcel', N'closed', N'open'),
  (N'parcel', N'cancelled', N'open'),
  (N'parcel', N'closed', N'shipped'),
  (N'parcel', N'open', N'cancelled'),
  (N'parcel', N'closed', N'cancelled'),
  (N'shipment', N'*', N'open'),
  (N'shipment', N'open', N'shipped'),
  (N'shipment', N'open', N'cancelled'),
  (N'task', N'*', N'open'),
  (N'task', N'open', N'assigned'),
  (N'task', N'assigned', N'open'),
  (N'task', N'assigned', N'in_progress'),
  (N'task', N'open', N'in_progress'),
  (N'task', N'in_progress', N'done'),
  (N'task', N'open', N'cancelled'),
  (N'task', N'assigned', N'cancelled'),
  (N'task', N'in_progress', N'cancelled')
GO
