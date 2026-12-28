-- Stowmesh — schema v4 for MariaDB 10.11+ (description: docs/data-model.md, decisions Z…: docs/decisions.md).
-- Source of truth (nothing is generated). Make every change in schema.pg.sql and schema.mssql.sql too;
-- tests/test_schema_parity.py compares the catalogs of all three databases after installing.
-- Schema = database: the driver (stowmesh/db.py) rewrites "stowmesh." to the database name chosen by the hosting.
-- Time in DATETIME(6) in UTC (the session has time_zone +00:00); JSON in LONGTEXT with CHECK; texts utf8mb4_bin (like PG:
-- case-sensitive, REGEXP in CHECK too). Partial indexes of PG: non-unique ones are whole here, unique ones go through a
-- generated invisible column (INVISIBLE — SELECT * does not return it) that is NULL outside the condition.

CREATE SEQUENCE stowmesh.wave_no_seq START WITH 1;

-- Z31: tag codes only from one number sequence (two printers never get the same code)
CREATE SEQUENCE stowmesh.tag_code_seq START WITH 1;

-- Z88: serial references of parcel codes (SSCC) printed by the system
CREATE SEQUENCE stowmesh.sscc_seq START WITH 1;

CREATE TABLE stowmesh.warehouse (
    id SMALLINT NOT NULL AUTO_INCREMENT,
    code VARCHAR(10) NOT NULL,
    name VARCHAR(200) NOT NULL,
    time_zone VARCHAR(64) DEFAULT 'Europe/Bratislava' NOT NULL,
    CONSTRAINT warehouse_pkey PRIMARY KEY (id),
    CONSTRAINT warehouse_ck1 CHECK (code REGEXP '^[A-Z0-9_]{1,10}$'),
    CONSTRAINT warehouse_code_key UNIQUE (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z107: the number of this installation: the queue of a scanner belongs to it, not to the address of the server
CREATE TABLE stowmesh.installation (
    id SMALLINT NOT NULL,
    installation UUID NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT installation_pkey PRIMARY KEY (id),
    CONSTRAINT installation_ck1 CHECK (id = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

INSERT INTO stowmesh.installation (id, installation) VALUES (1, UUID());

-- Z21, Z30, Z31, Z35: settings chosen by the customer (share of cycle counting, surplus threshold, …)
CREATE TABLE stowmesh.setting (
    warehouse_id SMALLINT NOT NULL,
    name VARCHAR(40) NOT NULL,
    value VARCHAR(200) NOT NULL,
    CONSTRAINT setting_pkey PRIMARY KEY (warehouse_id, name),
    CONSTRAINT setting_ck1 CHECK (name IN ('pick_count_pct', 'surplus_pct', 'surplus_qty', 'low_qty_confirm', 'tags_enabled',
    'signal_half_life_days', 'recount_daily', 'recount_min_score', 'later_limit',
    'live', 'pick_count_cooldown_days', 'returns_unannounced',
    'return_damaged_hold', 'receipt_damaged_hold', 'pick_grouping', 'pick_group_key', 'pick_release',
    'pick_assign', 'pick_abandon_min', 'route_start', 'route_end', 'pick_alloc',
    'pick_alloc_days', 'pick_min_life_days', 'pick_stop_s', 'pick_speed_mps', 'route_version',
    'issue_unannounced', 'loan_days', 'hold_erp_codes', 'count_check',
                                          'pick_help_places', 'parcel_check_block', 'short_release', 'sscc_prefix',
                                          'release_labels', 'label_printer', 'receipt_location', 'foreign_tag_pattern', 'label_sheet', 'putaway_reserve_min', 'putaway_new_item', 'abc_days', 'abc_split', 'offline_max_steps', 'offline_max_hours', 'notify_emails', 'notify_events', 'notify_new_goods_hours', 'loans_enabled', 'batch_move', 'receipt_location_shelf', 'profile', 'receipt_part_min', 'notify_erp_wait_hours')),
    CONSTRAINT setting_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.owner (
    id SMALLINT NOT NULL AUTO_INCREMENT,
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    CONSTRAINT owner_pkey PRIMARY KEY (id),
    CONSTRAINT owner_code_key UNIQUE (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.hold_code (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    CONSTRAINT hold_code_pkey PRIMARY KEY (code),
    CONSTRAINT hold_code_ck1 CHECK (code REGEXP '^[A-Z_]{1,20}$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.return_reason (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    CONSTRAINT return_reason_pkey PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z63: reason of an issue without an ERP document (damaged, sample, own use, loss …)
CREATE TABLE stowmesh.issue_reason (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    project_required BOOLEAN DEFAULT false NOT NULL,
    CONSTRAINT issue_reason_pkey PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- P4.2: shortage reason on top of the kind (not found / less at the place) — damaged, wrong goods …;
-- the list is kept by the supervisor, the scanner does not offer an inactive reason.
CREATE TABLE stowmesh.short_reason (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    is_active BOOLEAN DEFAULT true NOT NULL,
    CONSTRAINT short_reason_pkey PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z74: project (job) the goods are issued to; the list is kept by the office or sent by another system
-- (external_ref = id of the project there). An inactive project is not used for a new issue.
CREATE TABLE stowmesh.project (
    id INTEGER NOT NULL AUTO_INCREMENT,
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    is_active BOOLEAN DEFAULT true NOT NULL,
    external_ref VARCHAR(64),
    updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT project_pkey PRIMARY KEY (id),
    CONSTRAINT project_code_key UNIQUE (code),
    CONSTRAINT project_ck1 CHECK (CHAR_LENGTH(code) BETWEEN 1 AND 20)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.app_user (
    id INTEGER NOT NULL AUTO_INCREMENT,
    login VARCHAR(64) NOT NULL,
    display_name VARCHAR(200) NOT NULL,
    lang VARCHAR(3),   -- ISO 639; NULL = language of the device
    pin_hash VARCHAR(200),
    badge VARCHAR(64),   -- code of the personal card: scanned at login instead of typing the login (the PIN stays)
    email VARCHAR(254),   -- lower case; web console single sign-on matches the pass subject to it (docs/web-sso.md)
    prefs VARCHAR(2000),   -- the person's own app settings as JSON (sounds, V-Z4/Z5): they follow the person to every device
    is_active BOOLEAN DEFAULT true NOT NULL,
    CONSTRAINT app_user_lang_check CHECK (lang REGEXP '^[a-z]{2,3}$'),
    CONSTRAINT app_user_pkey PRIMARY KEY (id),
    CONSTRAINT app_user_login_key UNIQUE (login)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE UNIQUE INDEX app_user_badge ON stowmesh.app_user (badge);

CREATE UNIQUE INDEX app_user_email ON stowmesh.app_user (email);

-- Z64: holder of a loan — name (free text) and a unique identifier (staff number, card, company ID), optionally a user
CREATE TABLE stowmesh.borrower (
    id INTEGER NOT NULL AUTO_INCREMENT,
    ident VARCHAR(64) NOT NULL,
    name VARCHAR(200) NOT NULL,
    user_id INTEGER,
    note VARCHAR(500),
    is_active BOOLEAN DEFAULT true NOT NULL,
    CONSTRAINT borrower_pkey PRIMARY KEY (id),
    CONSTRAINT borrower_ident_key UNIQUE (ident),
    CONSTRAINT borrower_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z56 (K13): wrong PINs per login (also a non-existing one) and per device in the window until window_until; subject = 'login:…' or 'device:…'
CREATE TABLE stowmesh.pin_throttle (
    subject VARCHAR(80) NOT NULL,
    failures SMALLINT DEFAULT '0' NOT NULL,
    locked_until DATETIME(6),
    window_until DATETIME(6),
    CONSTRAINT pin_throttle_failures_check CHECK (failures >= 0),
    CONSTRAINT pin_throttle_pkey PRIMARY KEY (subject)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- web: one-time single sign-on pass (docs/web-sso.md) — a jti is accepted once
CREATE TABLE stowmesh.sso_pass (
    jti VARCHAR(128) NOT NULL,
    issuer VARCHAR(64) NOT NULL,
    used_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT sso_pass_pkey PRIMARY KEY (jti)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.device (
    id INTEGER NOT NULL AUTO_INCREMENT,
    code VARCHAR(40) NOT NULL,
    kind VARCHAR(20) NOT NULL,
    last_seen DATETIME(6),
    queue_steps INTEGER,
    queue_since DATETIME(6),
    app_version VARCHAR(40),
    CONSTRAINT device_kind_check CHECK (kind IN ('scanner', 'printer', 'pc', 'scale', 'integration')),
    CONSTRAINT device_pkey PRIMARY KEY (id),
    CONSTRAINT device_code_key UNIQUE (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.status_transition (
    entity VARCHAR(40) NOT NULL,
    from_status VARCHAR(20) NOT NULL,
    to_status VARCHAR(20) NOT NULL,
    CONSTRAINT status_transition_pkey PRIMARY KEY (entity, from_status, to_status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.parcel_type (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    tare_kg NUMERIC(8, 3) DEFAULT '0' NOT NULL,
    volume_l NUMERIC(10, 3),
    max_kg NUMERIC(8, 3),
    CONSTRAINT parcel_type_tare_kg_check CHECK (tare_kg >= 0),
    CONSTRAINT parcel_type_volume_l_check CHECK (volume_l > 0),
    CONSTRAINT parcel_type_max_kg_check CHECK (max_kg > 0),
    CONSTRAINT parcel_type_pkey PRIMARY KEY (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- docs/behaviour.md 3.5: way of moving (on foot, cart, forklift, car …); the list is chosen by the site
CREATE TABLE stowmesh.travel_mode (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    speed_mps NUMERIC(6, 2) NOT NULL,
    CONSTRAINT travel_mode_speed_mps_check CHECK (speed_mps > 0),
    CONSTRAINT travel_mode_pkey PRIMARY KEY (code),
    CONSTRAINT travel_mode_ck1 CHECK (code REGEXP '^[A-Za-z0-9_]{1,20}$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- docs/behaviour.md 3.5: cart type (compartments for cluster, limits); cart = location of kind cart with a type
CREATE TABLE stowmesh.cart_type (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    slots SMALLINT NOT NULL,
    max_volume_l NUMERIC(10, 3),
    max_weight_kg NUMERIC(10, 3),
    travel_mode VARCHAR(20),
    CONSTRAINT cart_type_slots_check CHECK (slots BETWEEN 1 AND 99),
    CONSTRAINT cart_type_max_volume_l_check CHECK (max_volume_l > 0),
    CONSTRAINT cart_type_max_weight_kg_check CHECK (max_weight_kg > 0),
    CONSTRAINT cart_type_pkey PRIMARY KEY (code),
    CONSTRAINT cart_type_travel_mode_fkey FOREIGN KEY(travel_mode) REFERENCES stowmesh.travel_mode (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.zone (
    id INTEGER NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    code VARCHAR(10) NOT NULL,
    name VARCHAR(200) NOT NULL,
    pick_area VARCHAR(40),
    CONSTRAINT zone_pkey PRIMARY KEY (id),
    CONSTRAINT zone_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT zone_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT zone_ck1 CHECK (CHAR_LENGTH(code) BETWEEN 1 AND 10),
    CONSTRAINT zone_ck2 CHECK (pick_area IS NULL OR CHAR_LENGTH(pick_area) BETWEEN 1 AND 40),
    CONSTRAINT zone_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.item (
    id BIGINT NOT NULL AUTO_INCREMENT,
    owner_id SMALLINT NOT NULL,
    sku VARCHAR(40) NOT NULL,
    name VARCHAR(200) NOT NULL,
    uom VARCHAR(10) DEFAULT 'ks' NOT NULL,
    weight_kg NUMERIC(10, 3),
    volume_l NUMERIC(10, 3),
    tag_tracked BOOLEAN DEFAULT false NOT NULL,
    fragile BOOLEAN DEFAULT false NOT NULL,
    is_active BOOLEAN DEFAULT true NOT NULL,
    category VARCHAR(40),
    min_qty NUMERIC(12, 3),
    purchase_price NUMERIC(14, 4),
    currency CHAR(3),
    pack_qty NUMERIC(12, 3),
    critical BOOLEAN DEFAULT false NOT NULL,
    updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT item_weight_kg_check CHECK (weight_kg >= 0),
    CONSTRAINT item_volume_l_check CHECK (volume_l >= 0),
    CONSTRAINT item_min_qty_check CHECK (min_qty >= 0 AND min_qty <= 1000000),
    CONSTRAINT item_purchase_price_check CHECK (purchase_price >= 0),
    CONSTRAINT item_pack_qty_check CHECK (pack_qty > 0 AND pack_qty <= 1000000),
    CONSTRAINT item_pkey PRIMARY KEY (id),
    CONSTRAINT item_owner_id_sku_key UNIQUE (owner_id, sku),
    CONSTRAINT item_id_owner_id_key UNIQUE (id, owner_id),
    CONSTRAINT item_ck1 CHECK (CHAR_LENGTH(sku) BETWEEN 1 AND 40),
    CONSTRAINT item_ck2 CHECK ((purchase_price IS NULL) = (currency IS NULL)),
    CONSTRAINT item_owner_id_fkey FOREIGN KEY(owner_id) REFERENCES stowmesh.owner (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.erp_system (
    id SMALLINT NOT NULL AUTO_INCREMENT,
    code VARCHAR(20) NOT NULL,
    adapter VARCHAR(40) NOT NULL,
    owner_id SMALLINT NOT NULL,
    doc_source VARCHAR(10) DEFAULT 'erp' NOT NULL,
    -- who cancels an order of this system: the ERP by a message, or the warehouse (the office), and the ERP is told
    cancel_source VARCHAR(10) DEFAULT 'erp' NOT NULL,
    -- documents the adapter cannot take over from the ERP, as it last said (POST /v1/inbox/waiting)
    waiting_docs INTEGER,
    waiting_since DATETIME(6),
    waiting_note VARCHAR(500),
    -- when its adapter last asked for messages (POST /v1/outbox/fetch)
    adapter_seen_at DATETIME(6),
    CONSTRAINT erp_system_pkey PRIMARY KEY (id),
    CONSTRAINT erp_system_doc_source_check CHECK (doc_source IN ('erp', 'wms')),
    CONSTRAINT erp_system_cancel_source_check CHECK (cancel_source IN ('erp', 'wms')),
    CONSTRAINT erp_system_id_owner_id_key UNIQUE (id, owner_id),
    CONSTRAINT erp_system_code_key UNIQUE (code),
    CONSTRAINT erp_system_owner_id_fkey FOREIGN KEY(owner_id) REFERENCES stowmesh.owner (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.user_role (
    user_id INTEGER NOT NULL,
    role VARCHAR(20) NOT NULL,
    CONSTRAINT user_role_role_check CHECK (role IN ('picker', 'receiver', 'counter', 'packer', 'supervisor', 'office', 'admin', 'integration', 'lender', 'locations')),
    CONSTRAINT user_role_pkey PRIMARY KEY (user_id, role),
    CONSTRAINT user_role_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- B3.4 (review v19 #2): the warehouses a person works in; no row = every warehouse. The server refuses the other ones
-- (commands, reads of their documents) and leaves them out of lists
CREATE TABLE stowmesh.user_warehouse (
    user_id INTEGER NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    CONSTRAINT user_warehouse_pkey PRIMARY KEY (user_id, warehouse_id),
    CONSTRAINT user_warehouse_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id) ON DELETE CASCADE,
    CONSTRAINT user_warehouse_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- B3.9 (Z98): e-mail notifications of the office - an event is mailed once (alerts.py); _start = switched on
CREATE TABLE stowmesh.notice_sent (
    warehouse_id SMALLINT NOT NULL,
    event_key VARCHAR(80) NOT NULL,
    sent_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT notice_sent_pkey PRIMARY KEY (warehouse_id, event_key),
    CONSTRAINT notice_sent_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.work_session (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id INTEGER NOT NULL,
    device_id INTEGER NOT NULL,
    started_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    ended_at DATETIME(6),
    CONSTRAINT work_session_pkey PRIMARY KEY (id),
    CONSTRAINT work_session_owner_key UNIQUE (id, device_id, user_id),
    CONSTRAINT work_session_ck1 CHECK (ended_at IS NULL OR ended_at >= started_at),
    CONSTRAINT work_session_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT work_session_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- PG: (device_id) WHERE ended_at IS NULL
ALTER TABLE stowmesh.work_session ADD COLUMN open_device_id INTEGER AS (CASE WHEN ended_at IS NULL THEN device_id END) VIRTUAL INVISIBLE;

CREATE UNIQUE INDEX work_session_open ON stowmesh.work_session (open_device_id);

-- API: access token (only its SHA-256 hash in the database). A device without a user may only sign in;
-- with a user and no session = service account (ERP, office); with a session = a person signed in on a device.
-- erp_system_id: the service account of an ERP adapter may use inbox, outbox and documents only of its own ERP system.
CREATE TABLE stowmesh.api_token (
    id BIGINT NOT NULL AUTO_INCREMENT,
    token_hash CHAR(64) NOT NULL,
    device_id INTEGER NOT NULL,
    user_id INTEGER,
    session_id BIGINT,
    erp_system_id SMALLINT,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    expires_at DATETIME(6),
    revoked_at DATETIME(6),
    CONSTRAINT api_token_pkey PRIMARY KEY (id),
    CONSTRAINT api_token_token_hash_key UNIQUE (token_hash),
    CONSTRAINT api_token_ck1 CHECK (session_id IS NULL OR user_id IS NOT NULL),
    CONSTRAINT api_token_ck2 CHECK (erp_system_id IS NULL OR (user_id IS NOT NULL AND session_id IS NULL)),
    CONSTRAINT api_token_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT api_token_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT api_token_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    -- Z57 (K26): a session token belongs to the device and the user of that session
    CONSTRAINT api_token_session_id_fkey FOREIGN KEY(session_id, device_id, user_id) REFERENCES stowmesh.work_session (id, device_id, user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX api_token_session ON stowmesh.api_token (session_id);

-- docs/behaviour.md 3.5: wave template = when it is released (manually, at times, at a count, continuously, by pickup).
-- Which orders belong to it is decided by the picking rules (pick_rule, parameter wave).
CREATE TABLE stowmesh.wave_template (
    id INTEGER NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    release_mode VARCHAR(20) NOT NULL,
    times VARCHAR(200),
    days VARCHAR(7),
    min_orders INTEGER,
    max_wait_min INTEGER,
    lead_min INTEGER,
    carrier_code VARCHAR(20),
    is_active BOOLEAN DEFAULT true NOT NULL,
    last_fired_at DATETIME(6),
    CONSTRAINT wave_template_release_mode_check CHECK (release_mode IN ('manual', 'scheduled', 'count', 'continuous', 'carrier')),
    CONSTRAINT wave_template_min_orders_check CHECK (min_orders > 0),
    CONSTRAINT wave_template_max_wait_min_check CHECK (max_wait_min > 0),
    CONSTRAINT wave_template_lead_min_check CHECK (lead_min >= 0),
    CONSTRAINT wave_template_pkey PRIMARY KEY (id),
    CONSTRAINT wave_template_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT wave_template_ck1 CHECK (days IS NULL OR days REGEXP '^[1-7]{1,7}$'),
    CONSTRAINT wave_template_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- docs/behaviour.md 3.5: pickup plan of carriers (used when the ERP document has no shipping time)
CREATE TABLE stowmesh.carrier_departure (
    id INTEGER NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    carrier_code VARCHAR(20) NOT NULL,
    days VARCHAR(7),
    depart_time CHAR(5) NOT NULL,
    lead_min INTEGER DEFAULT '60' NOT NULL,
    CONSTRAINT carrier_departure_lead_min_check CHECK (lead_min >= 0),
    CONSTRAINT carrier_departure_pkey PRIMARY KEY (id),
    CONSTRAINT carrier_departure_ck1 CHECK (days IS NULL OR days REGEXP '^[1-7]{1,7}$'),
    CONSTRAINT carrier_departure_ck2 CHECK (depart_time REGEXP '^([01][0-9]|2[0-3]):[0-5][0-9]$'),
    CONSTRAINT carrier_departure_warehouse_id_carrier_code_depart_time_key UNIQUE (warehouse_id, carrier_code, depart_time),
    CONSTRAINT carrier_departure_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- docs/behaviour.md 3.5: wave = group of orders released at once (continuous release creates a wave too — a trace back)
CREATE TABLE stowmesh.wave (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    wave_no BIGINT DEFAULT NEXT VALUE FOR stowmesh.wave_no_seq NOT NULL,
    template_id INTEGER,
    release_mode VARCHAR(20) DEFAULT 'manual' NOT NULL,
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    cancel_reason VARCHAR(500),
    cutoff_at DATETIME(6),
    created_by INTEGER,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    released_by INTEGER,
    released_at DATETIME(6),
    done_at DATETIME(6),
    CONSTRAINT wave_release_mode_check CHECK (release_mode IN ('manual', 'scheduled', 'count', 'continuous', 'carrier')),
    CONSTRAINT wave_status_check CHECK (status IN ('open', 'released', 'picking', 'done', 'cancelled')),
    CONSTRAINT wave_pkey PRIMARY KEY (id),
    CONSTRAINT wave_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT wave_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT wave_template_id_fkey FOREIGN KEY(template_id) REFERENCES stowmesh.wave_template (id),
    CONSTRAINT wave_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT wave_released_by_fkey FOREIGN KEY(released_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT wave_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT wave_ck2 CHECK (status = 'open' OR status = 'cancelled' OR released_at IS NOT NULL),
    CONSTRAINT wave_wave_no_key UNIQUE (wave_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX wave_live ON stowmesh.wave (warehouse_id, status);

-- docs/behaviour.md 3.5: shipment = orders with the same key (pick_group_key) when grouping is pick or higher.
-- group_key = hash of the key (SHA-256); there is at most one open shipment per key, orders of later waves join
-- it. handling_unit and parcel: the shipment leaves whole at once, carrier_doc_no = the carrier's document.
CREATE TABLE stowmesh.shipment (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    group_key CHAR(64) NOT NULL,
    merge_level VARCHAR(20) NOT NULL,
    carrier_code VARCHAR(20),
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    cancel_reason VARCHAR(500),
    carrier_doc_no VARCHAR(64),
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    shipped_at DATETIME(6),
    CONSTRAINT shipment_merge_level_check CHECK (merge_level IN ('pick', 'handling_unit', 'parcel')),
    CONSTRAINT shipment_status_check CHECK (status IN ('open', 'shipped', 'cancelled')),
    CONSTRAINT shipment_pkey PRIMARY KEY (id),
    CONSTRAINT shipment_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT shipment_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT shipment_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT shipment_ck2 CHECK (((shipped_at IS NOT NULL) AND (status = 'shipped')) OR (NOT (shipped_at IS NOT NULL) AND NOT (status = 'shipped')))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- PG: (warehouse_id, group_key) WHERE status = 'open'; MariaDB does not allow a CHAR column in a generated expression
-- (the value depends on sql_mode PAD_CHAR_TO_FULL_LENGTH) — so the NULL outside the condition carries the warehouse
ALTER TABLE stowmesh.shipment ADD COLUMN open_warehouse_id SMALLINT AS (CASE WHEN status = 'open' THEN warehouse_id END) VIRTUAL INVISIBLE;

CREATE UNIQUE INDEX shipment_open_key ON stowmesh.shipment (open_warehouse_id, group_key);

-- docs/behaviour.md 3.5: space — a tree of any depth (site → building → hall → aisle …), the warehouse names the
-- levels itself (level_name). inner_rule = how the inside of the space is derived until the warehouse gives a graph:
-- graph (nodes and edges), fixed (fixed time/metres), sequence (walk_seq × step), coords (coordinates of locations and nodes).
CREATE TABLE stowmesh.space (
    id INTEGER NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    parent_id INTEGER,
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    level_name VARCHAR(40) NOT NULL,
    inner_rule VARCHAR(20) DEFAULT 'graph' NOT NULL,
    inner_params LONGTEXT DEFAULT '{}' NOT NULL,
    stop_s NUMERIC(8, 1),
    CONSTRAINT space_inner_rule_check CHECK (inner_rule IN ('graph', 'fixed', 'sequence', 'coords')),
    CONSTRAINT space_stop_s_check CHECK (stop_s >= 0),
    CONSTRAINT space_pkey PRIMARY KEY (id),
    CONSTRAINT space_inner_params_json CHECK (JSON_VALID(inner_params) AND JSON_TYPE(inner_params) = 'OBJECT'),
    CONSTRAINT space_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT space_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT space_ck1 CHECK (code REGEXP '^[A-Z0-9_-]{1,20}$'),
    CONSTRAINT space_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT space_parent_id_warehouse_id_fkey FOREIGN KEY(parent_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- space_ck2 (a space is not its own parent): a CHECK in MariaDB must not use an AUTO_INCREMENT column — a trigger guards it
-- with the same error as a broken CHECK (4025); tests/test_schema_parity.py counts it as the constraint space_ck2
CREATE TRIGGER space_ck2_insert BEFORE INSERT ON stowmesh.space FOR EACH ROW IF NEW.parent_id = NEW.id THEN SIGNAL SQLSTATE '23000' SET MYSQL_ERRNO = 4025, MESSAGE_TEXT = 'CONSTRAINT `space_ck2` failed for `space`'; END IF;

CREATE TRIGGER space_ck2_update BEFORE UPDATE ON stowmesh.space FOR EACH ROW IF NEW.parent_id = NEW.id THEN SIGNAL SQLSTATE '23000' SET MYSQL_ERRNO = 4025, MESSAGE_TEXT = 'CONSTRAINT `space_ck2` failed for `space`'; END IF;

CREATE INDEX space_parent ON stowmesh.space (parent_id);

-- Z29/Z31: tag (labelled goods) = location of kind 'tag' nested in a rack location; the parent has the zone and route.
-- Tag code TG + 9 digits from tag_code_seq + a check digit, or a foreign code taken over from tag_import (Z72);
-- no other location may have the form TG… (E14).
CREATE TABLE stowmesh.location (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    zone_id INTEGER,
    code VARCHAR(20) NOT NULL,
    kind VARCHAR(20) NOT NULL,
    parent_id BIGINT,
    parent_kind VARCHAR(20),
    tag_item_id BIGINT,
    walk_seq INTEGER,
    space_id INTEGER,
    node_id BIGINT,
    x NUMERIC(10, 2),
    y NUMERIC(10, 2),
    z NUMERIC(10, 2),
    cart_type_code VARCHAR(20),
    -- B1 variant 4: what the place takes (sum of the quantities, litres, kg); NULL = no limit
    max_qty NUMERIC(12, 3),
    max_volume_l NUMERIC(10, 3),
    max_weight_kg NUMERIC(10, 3),
    -- Z101: the last scan that found the tag where it is recorded (such a step moves nothing)
    tag_seen_at DATETIME(6),
    is_active BOOLEAN DEFAULT true NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT location_kind_check CHECK (kind IN ('storage', 'pick', 'receiving', 'shipping', 'cart', 'quarantine', 'tag', 'loan')),
    CONSTRAINT location_pkey PRIMARY KEY (id),
    CONSTRAINT location_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT location_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT location_id_kind_key UNIQUE (id, kind),
    CONSTRAINT location_id_tag_item_id_key UNIQUE (id, tag_item_id),
    CONSTRAINT location_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id),
    CONSTRAINT location_parent_id_warehouse_id_fkey FOREIGN KEY(parent_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT location_parent_id_parent_kind_fkey FOREIGN KEY(parent_id, parent_kind) REFERENCES stowmesh.location (id, kind),
    CONSTRAINT location_tag_item_id_fkey FOREIGN KEY(tag_item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT location_ck1 CHECK (code REGEXP '^[A-Z0-9-]{1,20}$'),
    CONSTRAINT location_ck2 CHECK ((kind = 'tag' AND parent_id IS NOT NULL AND parent_kind IS NOT NULL AND tag_item_id IS NOT NULL AND zone_id IS NULL) OR (kind <> 'tag' AND parent_id IS NULL AND parent_kind IS NULL AND tag_item_id IS NULL AND zone_id IS NOT NULL)),
    CONSTRAINT location_ck3 CHECK (parent_kind IS NULL OR parent_kind <> 'tag'),
    CONSTRAINT location_ck4 CHECK (kind = 'tag' OR code NOT REGEXP '^TG[0-9]{10}$'),
    CONSTRAINT location_ck5 CHECK (kind <> 'tag' OR (space_id IS NULL AND node_id IS NULL AND x IS NULL AND y IS NULL AND z IS NULL)),
    CONSTRAINT location_ck7 CHECK (node_id IS NULL OR space_id IS NOT NULL),
    CONSTRAINT location_ck6 CHECK (cart_type_code IS NULL OR kind = 'cart'),
    CONSTRAINT location_max_qty_check CHECK (max_qty > 0 AND max_qty <= 1000000000),
    CONSTRAINT location_max_volume_l_check CHECK (max_volume_l > 0),
    CONSTRAINT location_max_weight_kg_check CHECK (max_weight_kg > 0),
    CONSTRAINT location_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT location_cart_type_code_fkey FOREIGN KEY(cart_type_code) REFERENCES stowmesh.cart_type (code),
    CONSTRAINT location_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX location_space ON stowmesh.location (space_id);

-- E14: a tag code is unique across warehouses (a label printed for one warehouse used in another)
-- PG: (code) WHERE kind = 'tag'
ALTER TABLE stowmesh.location ADD COLUMN tag_code VARCHAR(20) AS (CASE WHEN kind = 'tag' THEN code END) VIRTUAL INVISIBLE;

CREATE UNIQUE INDEX location_tag_code ON stowmesh.location (tag_code);

-- tags under a rack location (counting the whole location, picking from any tag)
CREATE INDEX location_parent ON stowmesh.location (parent_id);

-- docs/behaviour.md 3.5: path node in a space (door, end of an aisle, ramp, lift, transfer, place in front of a rack).
-- is_entry = entry into the space from outside; transfer_s = time to change the way of moving at this place.
-- A location is tied to a node by location.node_id (finest detail: every location at its own node).
CREATE TABLE stowmesh.route_node (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    space_id INTEGER NOT NULL,
    code VARCHAR(40) NOT NULL,
    kind VARCHAR(20) DEFAULT 'point' NOT NULL,
    is_entry BOOLEAN DEFAULT false NOT NULL,
    transfer_s NUMERIC(8, 1),
    x NUMERIC(10, 2),
    y NUMERIC(10, 2),
    z NUMERIC(10, 2),
    CONSTRAINT route_node_kind_check CHECK (kind IN ('point', 'door', 'aisle_end', 'aisle', 'junction', 'dock', 'lift', 'parking', 'transfer')),
    CONSTRAINT route_node_transfer_s_check CHECK (transfer_s >= 0),
    CONSTRAINT route_node_pkey PRIMARY KEY (id),
    CONSTRAINT route_node_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT route_node_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT route_node_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX route_node_space ON stowmesh.route_node (space_id);

ALTER TABLE stowmesh.location ADD CONSTRAINT location_node_id_warehouse_id_fkey FOREIGN KEY(node_id, warehouse_id) REFERENCES stowmesh.route_node (id, warehouse_id);

CREATE INDEX location_node ON stowmesh.location (node_id);

-- edge = path between two nodes (also of different spaces): metres and/or seconds, direction, allowed ways of moving
-- (modes = travel_mode codes separated by commas; empty = all)
CREATE TABLE stowmesh.route_edge (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    from_node_id BIGINT NOT NULL,
    to_node_id BIGINT NOT NULL,
    meters NUMERIC(10, 2),
    seconds NUMERIC(10, 1),
    one_way BOOLEAN DEFAULT false NOT NULL,
    modes VARCHAR(200),
    CONSTRAINT route_edge_meters_check CHECK (meters >= 0),
    CONSTRAINT route_edge_seconds_check CHECK (seconds >= 0),
    CONSTRAINT route_edge_pkey PRIMARY KEY (id),
    CONSTRAINT route_edge_from_node_id_to_node_id_key UNIQUE (from_node_id, to_node_id),
    CONSTRAINT route_edge_ck1 CHECK (from_node_id <> to_node_id),
    CONSTRAINT route_edge_ck2 CHECK (meters IS NOT NULL OR seconds IS NOT NULL),
    CONSTRAINT route_edge_from_node_id_warehouse_id_fkey FOREIGN KEY(from_node_id, warehouse_id) REFERENCES stowmesh.route_node (id, warehouse_id),
    CONSTRAINT route_edge_to_node_id_warehouse_id_fkey FOREIGN KEY(to_node_id, warehouse_id) REFERENCES stowmesh.route_node (id, warehouse_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX route_edge_to ON stowmesh.route_edge (to_node_id);

CREATE TABLE stowmesh.item_barcode (
    item_id BIGINT NOT NULL,
    barcode VARCHAR(64) NOT NULL,
    learned_by INTEGER,
    learned_at DATETIME(6),
    CONSTRAINT item_barcode_pkey PRIMARY KEY (item_id, barcode),
    CONSTRAINT item_barcode_ck1 CHECK (CHAR_LENGTH(barcode) BETWEEN 4 AND 64),
    CONSTRAINT item_barcode_ck2 CHECK (barcode NOT REGEXP '^TG[0-9]{10}$'),
    CONSTRAINT item_barcode_ck3 CHECK ((learned_by IS NULL) = (learned_at IS NULL)),
    CONSTRAINT item_barcode_learned_by_fkey FOREIGN KEY(learned_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT item_barcode_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX item_barcode_barcode ON stowmesh.item_barcode (barcode);

CREATE TABLE stowmesh.item_text (
    item_id BIGINT NOT NULL,
    lang VARCHAR(8) NOT NULL,
    name VARCHAR(200) NOT NULL,
    CONSTRAINT item_text_pkey PRIMARY KEY (item_id, lang),
    CONSTRAINT item_text_ck1 CHECK (CHAR_LENGTH(lang) BETWEEN 2 AND 8),
    CONSTRAINT item_text_ck2 CHECK (CHAR_LENGTH(name) >= 1),
    CONSTRAINT item_text_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.item_image (
    item_id BIGINT NOT NULL,
    seq SMALLINT NOT NULL,
    content_type VARCHAR(20) NOT NULL,
    data LONGBLOB NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 CHAR(64) NOT NULL,
    updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT item_image_pkey PRIMARY KEY (item_id, seq),
    CONSTRAINT item_image_ck1 CHECK (seq BETWEEN 1 AND 20),
    CONSTRAINT item_image_ck2 CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp')),
    CONSTRAINT item_image_ck3 CHECK (size_bytes BETWEEN 1 AND 5000000),
    CONSTRAINT item_image_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.item_code (
    item_id BIGINT NOT NULL,
    kind VARCHAR(20) NOT NULL,
    code VARCHAR(64) NOT NULL,
    CONSTRAINT item_code_pkey PRIMARY KEY (item_id, kind, code),
    CONSTRAINT item_code_ck1 CHECK (CHAR_LENGTH(kind) BETWEEN 1 AND 20),
    CONSTRAINT item_code_ck2 CHECK (CHAR_LENGTH(code) BETWEEN 1 AND 64),
    CONSTRAINT item_code_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX item_code_code ON stowmesh.item_code (code);

CREATE TABLE stowmesh.putaway_rule (
    id INTEGER NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    zone_id INTEGER,
    from_code VARCHAR(20) NOT NULL,
    to_code VARCHAR(20) NOT NULL,
    item_class VARCHAR(20),
    priority SMALLINT DEFAULT '100' NOT NULL,
    CONSTRAINT putaway_rule_pkey PRIMARY KEY (id),
    CONSTRAINT putaway_rule_ck1 CHECK (from_code <= to_code),
    CONSTRAINT putaway_rule_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id),
    CONSTRAINT putaway_rule_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.erp_item_ref (
    erp_system_id SMALLINT NOT NULL,
    owner_id SMALLINT NOT NULL,
    erp_code VARCHAR(64) NOT NULL,
    item_id BIGINT NOT NULL,
    erp_version INTEGER,
    CONSTRAINT erp_item_ref_pkey PRIMARY KEY (erp_system_id, erp_code, item_id),
    CONSTRAINT erp_item_ref_erp_system_id_owner_id_fkey FOREIGN KEY(erp_system_id, owner_id) REFERENCES stowmesh.erp_system (id, owner_id),
    CONSTRAINT erp_item_ref_item_id_owner_id_fkey FOREIGN KEY(item_id, owner_id) REFERENCES stowmesh.item (id, owner_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX erp_item_ref_item ON stowmesh.erp_item_ref (item_id);

-- Z8: hash of the command and arguments; Z38: final = false for the result "waiting for replanning" (a repeat does the step)
-- Z57 (K11): a step belongs to a scope — a device (step_scope = device_id) or messages from ERP (step_scope = 0)
CREATE TABLE stowmesh.client_command (
    step_scope INTEGER NOT NULL,
    client_step_id UUID NOT NULL,
    device_id INTEGER NOT NULL,
    session_id BIGINT,
    command VARCHAR(40) NOT NULL,
    fingerprint CHAR(64) NOT NULL,
    final BOOLEAN DEFAULT true NOT NULL,
    client_time DATETIME(6),
    scan_time DATETIME(6),
    received_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    result LONGTEXT NOT NULL,
    CONSTRAINT client_command_pkey PRIMARY KEY (step_scope, client_step_id),
    CONSTRAINT client_command_scope_ck CHECK (step_scope = device_id OR step_scope = 0),
    CONSTRAINT client_command_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT client_command_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX client_command_age ON stowmesh.client_command (received_at);

-- Z107: a step is found by its id also when the scanner was connected as another device
CREATE INDEX client_command_step ON stowmesh.client_command (client_step_id);

-- Z104: steps of the scanners the server refused (stowmesh/refusals.py); late = sent long after the scan (from the
-- queue of a scanner without network), those the office settles.
CREATE TABLE stowmesh.refused_step (
    id BIGINT NOT NULL AUTO_INCREMENT,
    device_id INTEGER NOT NULL,
    client_step_id UUID NOT NULL,
    user_id INTEGER,
    warehouse_id SMALLINT,
    command VARCHAR(40) NOT NULL,
    args VARCHAR(4000) NOT NULL,
    step_lines LONGTEXT,
    code VARCHAR(40) NOT NULL,
    message VARCHAR(4000) NOT NULL,
    client_time DATETIME(6),
    refused_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    tries INTEGER DEFAULT 1 NOT NULL,
    late BOOLEAN DEFAULT false NOT NULL,
    dropped_at DATETIME(6),
    settled_at DATETIME(6),
    settled_by INTEGER,
    note VARCHAR(500),
    CONSTRAINT refused_step_pkey PRIMARY KEY (id),
    CONSTRAINT refused_step_step_key UNIQUE (device_id, client_step_id),
    CONSTRAINT refused_step_ck1 CHECK (settled_at IS NULL OR (settled_by IS NOT NULL AND note IS NOT NULL)),
    CONSTRAINT refused_step_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT refused_step_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT refused_step_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT refused_step_settled_by_fkey FOREIGN KEY(settled_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX refused_step_time ON stowmesh.refused_step (refused_at);

CREATE INDEX refused_step_step ON stowmesh.refused_step (client_step_id);

CREATE INDEX refused_step_waiting ON stowmesh.refused_step (settled_at, late);

CREATE INDEX refused_step_dropped ON stowmesh.refused_step (dropped_at);

CREATE TABLE stowmesh.status_history (
    id BIGINT NOT NULL AUTO_INCREMENT,
    entity VARCHAR(40) NOT NULL,
    entity_id BIGINT NOT NULL,
    sub_id BIGINT,
    from_status VARCHAR(20),
    to_status VARCHAR(20) NOT NULL,
    changed_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    user_id INTEGER,
    device_id INTEGER,
    session_id BIGINT,
    reason VARCHAR(500),
    CONSTRAINT status_history_pkey PRIMARY KEY (id),
    CONSTRAINT status_history_ck1 CHECK (to_status NOT IN ('cancelled', 'rejected') OR reason IS NOT NULL),
    CONSTRAINT status_history_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT status_history_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT status_history_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX status_history_entity ON stowmesh.status_history (entity, entity_id);

CREATE TABLE stowmesh.tag_print (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    first_no BIGINT NOT NULL,
    last_no BIGINT NOT NULL,
    printed_by INTEGER NOT NULL,
    device_id INTEGER,
    printed_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    batch_id BIGINT,
    CONSTRAINT tag_print_pkey PRIMARY KEY (id),
    CONSTRAINT tag_print_ck1 CHECK (first_no >= 1 AND first_no <= last_no AND last_no <= 999999999),
    CONSTRAINT tag_print_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT tag_print_printed_by_fkey FOREIGN KEY(printed_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT tag_print_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX tag_print_range ON stowmesh.tag_print (first_no, last_no);

-- Z72: foreign tag code taken over from the original system (labels already stuck on the goods); works as a tag TG….
-- It must not have the form TG… nor be a location code or an item barcode (guarded by the command and invariant 21).
CREATE TABLE stowmesh.tag_import (
    code VARCHAR(20) NOT NULL,
    source VARCHAR(40) NOT NULL,
    imported_by INTEGER NOT NULL,
    imported_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT tag_import_pkey PRIMARY KEY (code),
    CONSTRAINT tag_import_ck1 CHECK (code REGEXP '^[A-Z0-9-]{1,20}$' AND code NOT REGEXP '^TG[0-9]{10}$'),
    CONSTRAINT tag_import_imported_by_fkey FOREIGN KEY(imported_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE stowmesh.inbound_order (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    erp_system_id SMALLINT NOT NULL,
    erp_doc_id VARCHAR(64) NOT NULL,
    erp_doc_no VARCHAR(40) NOT NULL,
    erp_version INTEGER DEFAULT '1' NOT NULL,
    kind VARCHAR(20) NOT NULL,
    supplier_ref VARCHAR(100),
    expected_at DATETIME(6),
    hold_on_receipt VARCHAR(20),
    origin VARCHAR(10) DEFAULT 'erp' NOT NULL,
    orig_doc_no VARCHAR(40),
    note VARCHAR(500),
    status VARCHAR(20) DEFAULT 'expected' NOT NULL,
    cancel_reason VARCHAR(500),
    discrepancies_confirmed_by INTEGER,
    discrepancies_confirmed_at DATETIME(6),
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT inbound_order_erp_version_check CHECK (erp_version >= 1),
    CONSTRAINT inbound_order_kind_check CHECK (kind IN ('purchase', 'customer_return', 'transfer_in')),
    CONSTRAINT inbound_order_origin_check CHECK (origin IN ('erp', 'wms')),
    CONSTRAINT inbound_order_status_check CHECK (status IN ('expected', 'receiving', 'received', 'closed', 'cancelled')),
    CONSTRAINT inbound_order_pkey PRIMARY KEY (id),
    CONSTRAINT inbound_order_erp_system_id_erp_doc_id_key UNIQUE (erp_system_id, erp_doc_id),
    CONSTRAINT inbound_order_ck1 CHECK (((discrepancies_confirmed_by IS NULL) AND (discrepancies_confirmed_at IS NULL)) OR (NOT (discrepancies_confirmed_by IS NULL) AND NOT (discrepancies_confirmed_at IS NULL))),
    CONSTRAINT inbound_order_ck2 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    -- Z40: a document created in the warehouse is a customer return; Z70: or a receipt without a document in a warehouse without ERP
    CONSTRAINT inbound_order_ck3 CHECK (origin = 'erp' OR kind IN ('customer_return', 'purchase')),
    CONSTRAINT inbound_order_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT inbound_order_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT inbound_order_hold_on_receipt_fkey FOREIGN KEY(hold_on_receipt) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT inbound_order_discrepancies_confirmed_by_fkey FOREIGN KEY(discrepancies_confirmed_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX inbound_order_doc_no ON stowmesh.inbound_order (erp_doc_no);

-- Z35: receipt part = one partial receipt to ERP; every part has its own lot on the line
CREATE TABLE stowmesh.receipt_part (
    id BIGINT NOT NULL AUTO_INCREMENT,
    order_id BIGINT NOT NULL,
    part_no INTEGER NOT NULL,
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    send_no INTEGER DEFAULT '1' NOT NULL,
    cancel_reason VARCHAR(500),
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    queued_at DATETIME(6),
    confirmed_at DATETIME(6),
    CONSTRAINT receipt_part_part_no_check CHECK (part_no >= 1),
    CONSTRAINT receipt_part_status_check CHECK (status IN ('open', 'queued', 'confirmed', 'rejected')),
    CONSTRAINT receipt_part_send_no_check CHECK (send_no >= 1),
    CONSTRAINT receipt_part_pkey PRIMARY KEY (id),
    CONSTRAINT receipt_part_order_id_part_no_key UNIQUE (order_id, part_no),
    CONSTRAINT receipt_part_ck1 CHECK ((status = 'open') = (queued_at IS NULL)),
    CONSTRAINT receipt_part_ck2 CHECK ((status = 'confirmed') = (confirmed_at IS NOT NULL)),
    CONSTRAINT receipt_part_ck3 CHECK (NOT (status IN ('rejected')) OR cancel_reason IS NOT NULL),
    CONSTRAINT receipt_part_order_id_fkey FOREIGN KEY(order_id) REFERENCES stowmesh.inbound_order (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- PG: (order_id) WHERE status = 'open'
ALTER TABLE stowmesh.receipt_part ADD COLUMN open_order_id BIGINT AS (CASE WHEN status = 'open' THEN order_id END) VIRTUAL INVISIBLE;

CREATE UNIQUE INDEX receipt_part_open ON stowmesh.receipt_part (open_order_id);

CREATE TABLE stowmesh.outbound_order (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    erp_system_id SMALLINT NOT NULL,
    erp_doc_id VARCHAR(64) NOT NULL,
    erp_doc_no VARCHAR(40) NOT NULL,
    erp_version INTEGER DEFAULT '1' NOT NULL,
    kind VARCHAR(20) NOT NULL,
    customer_ref VARCHAR(100),
    ship_to LONGTEXT,
    carrier_code VARCHAR(20),
    channel VARCHAR(40),
    attrs LONGTEXT,
    priority SMALLINT DEFAULT '50' NOT NULL,
    due_at DATETIME(6),
    wave_id BIGINT,
    shipment_id BIGINT,
    status VARCHAR(20) DEFAULT 'new' NOT NULL,
    cancel_reason VARCHAR(500),
    picker_id INTEGER,
    note VARCHAR(4000),
    priority_set_by INTEGER,
    priority_set_at DATETIME(6),
    erp_priority SMALLINT,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT outbound_order_erp_version_check CHECK (erp_version >= 1),
    CONSTRAINT outbound_order_kind_check CHECK (kind IN ('sale', 'transfer_out', 'return_to_supplier')),
    CONSTRAINT outbound_order_priority_check CHECK (priority BETWEEN 0 AND 100),
    CONSTRAINT outbound_order_erp_priority_check CHECK (erp_priority BETWEEN 0 AND 100),
    CONSTRAINT outbound_order_status_check CHECK (status IN ('new', 'allocated', 'short', 'released', 'picking', 'picked', 'packed', 'confirmed', 'shipped', 'cancel_pending', 'cancelled')),
    CONSTRAINT outbound_order_pkey PRIMARY KEY (id),
    CONSTRAINT outbound_order_priority_set_by_fkey FOREIGN KEY(priority_set_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT outbound_order_ship_to_json CHECK (JSON_VALID(ship_to) AND JSON_TYPE(ship_to) = 'OBJECT'),
    CONSTRAINT outbound_order_attrs_json CHECK (JSON_VALID(attrs) AND JSON_TYPE(attrs) = 'OBJECT'),
    CONSTRAINT outbound_order_erp_system_id_erp_doc_id_key UNIQUE (erp_system_id, erp_doc_id),
    CONSTRAINT outbound_order_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT outbound_order_wave_id_warehouse_id_fkey FOREIGN KEY(wave_id, warehouse_id) REFERENCES stowmesh.wave (id, warehouse_id),
    CONSTRAINT outbound_order_shipment_id_warehouse_id_fkey FOREIGN KEY(shipment_id, warehouse_id) REFERENCES stowmesh.shipment (id, warehouse_id),
    CONSTRAINT outbound_order_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT outbound_order_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT outbound_order_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT outbound_order_picker_id_fkey FOREIGN KEY(picker_id) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX outbound_order_wave ON stowmesh.outbound_order (wave_id);

CREATE INDEX outbound_order_shipment ON stowmesh.outbound_order (shipment_id);

CREATE INDEX outbound_order_doc_no ON stowmesh.outbound_order (erp_doc_no);

CREATE INDEX outbound_order_live ON stowmesh.outbound_order (warehouse_id, status, priority DESC, due_at);

-- Z28: in also the ERP confirmations (ack/nack of a receipt part and of stock reconciliations)
CREATE TABLE stowmesh.inbox_message (
    id BIGINT NOT NULL AUTO_INCREMENT,
    erp_system_id SMALLINT NOT NULL,
    doc_kind VARCHAR(20) NOT NULL,
    action VARCHAR(10) NOT NULL,
    erp_doc_id VARCHAR(64) NOT NULL,
    erp_version INTEGER NOT NULL,
    payload LONGTEXT NOT NULL,
    status VARCHAR(20) DEFAULT 'received' NOT NULL,
    line_results LONGTEXT,
    attempts INTEGER DEFAULT '0' NOT NULL,
    last_error VARCHAR(2000),
    received_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    processed_at DATETIME(6),
    CONSTRAINT inbox_message_doc_kind_check CHECK (doc_kind IN ('item', 'inbound_order', 'outbound_order', 'receipt_part')),
    CONSTRAINT inbox_message_action_check CHECK (action IN ('upsert', 'cancel', 'ack', 'nack')),
    CONSTRAINT inbox_message_erp_version_check CHECK (erp_version >= 1),
    CONSTRAINT inbox_message_status_check CHECK (status IN ('received', 'failed', 'applied', 'rejected', 'superseded')),
    CONSTRAINT inbox_message_attempts_check CHECK (attempts >= 0),
    CONSTRAINT inbox_message_pkey PRIMARY KEY (id),
    CONSTRAINT inbox_message_erp_system_id_doc_kind_erp_doc_id_erp_version_key UNIQUE (erp_system_id, doc_kind, erp_doc_id, erp_version),
    CONSTRAINT inbox_message_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX inbox_pending ON stowmesh.inbox_message (doc_kind, received_at);

-- Z28, Z34, Z35: catalog of outgoing messages; stock.adjusted is gone (Z6)
CREATE TABLE stowmesh.outbox_message (
    id BIGINT NOT NULL AUTO_INCREMENT,
    erp_system_id SMALLINT NOT NULL,
    message_type VARCHAR(40) NOT NULL,
    aggregate_kind VARCHAR(20) NOT NULL,
    aggregate_id BIGINT NOT NULL,
    seq INTEGER NOT NULL,
    payload LONGTEXT NOT NULL,
    idempotency_key VARCHAR(100),
    status VARCHAR(20) DEFAULT 'pending' NOT NULL,
    attempts INTEGER DEFAULT '0' NOT NULL,
    lease_token VARCHAR(32),
    handed_at DATETIME(6),
    -- the adapter put it off for the first time: the ERP does not process it since
    put_off_at DATETIME(6),
    next_attempt_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    last_error VARCHAR(2000),
    resolved_by INTEGER,
    resolved_note VARCHAR(500),
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT outbox_message_message_type_check CHECK (message_type IN ('order.ack', 'order.nack', 'receipt.progress', 'receipt.closed', 'pick.confirmed', 'shipment.confirmed', 'order.cancel.result', 'order.version.rejected', 'stock.available', 'stock.snapshot', 'stock.issued', 'stock.hold_changed', 'stock.adjusted')),
    CONSTRAINT outbox_message_aggregate_kind_check CHECK (aggregate_kind IN ('inbound_order', 'outbound_order', 'stock', 'stock_issue', 'difference_batch')),
    CONSTRAINT outbox_message_seq_check CHECK (seq >= 1),
    CONSTRAINT outbox_message_status_check CHECK (status IN ('pending', 'sent', 'acked', 'rejected', 'dead', 'resolved')),
    CONSTRAINT outbox_message_attempts_check CHECK (attempts >= 0),
    CONSTRAINT outbox_message_pkey PRIMARY KEY (id),
    CONSTRAINT outbox_message_ck1 CHECK ((status = 'resolved') = (resolved_by IS NOT NULL) AND (status = 'resolved') = (resolved_note IS NOT NULL)),
    CONSTRAINT outbox_message_erp_system_id_aggregate_kind_aggregate_id_seq_ke UNIQUE (erp_system_id, aggregate_kind, aggregate_id, seq),
    CONSTRAINT outbox_message_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT outbox_message_resolved_by_fkey FOREIGN KEY(resolved_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX outbox_due ON stowmesh.outbox_message (message_type, next_attempt_at);

-- review v23 A18: what the ERP did not take, on the board and in the e-mails; the queue keeps every message ever sent
CREATE INDEX outbox_failed ON stowmesh.outbox_message (status, id);

-- K6: a repeated send has its own key (send number), ERP deduplicates by it
CREATE UNIQUE INDEX outbox_idempotency ON stowmesh.outbox_message (erp_system_id, idempotency_key);

CREATE TABLE stowmesh.event_log (
    id BIGINT NOT NULL AUTO_INCREMENT,
    occurred_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    event_type VARCHAR(40) NOT NULL,
    user_id INTEGER,
    device_id INTEGER,
    session_id BIGINT,
    payload LONGTEXT DEFAULT '{}' NOT NULL,
    CONSTRAINT event_log_pkey PRIMARY KEY (id, occurred_at),
    CONSTRAINT event_log_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT event_log_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT event_log_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- record of app use (screens, scans, taps, server responses) — basis for improving the screens;
-- (device_id, run_id, seq) = order within one run of the app, a repeated send of a batch is written once
CREATE TABLE stowmesh.ui_event (
    id BIGINT NOT NULL AUTO_INCREMENT,
    device_id INTEGER NOT NULL,
    user_id INTEGER,
    session_id BIGINT,
    run_id VARCHAR(32) NOT NULL,
    seq INTEGER NOT NULL,
    occurred_at DATETIME(6) NOT NULL,
    received_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    clock_skew_ms BIGINT NOT NULL,
    screen VARCHAR(60),
    kind VARCHAR(20) NOT NULL,
    payload LONGTEXT DEFAULT '{}' NOT NULL,
    CONSTRAINT ui_event_seq_check CHECK (seq >= 0),
    CONSTRAINT ui_event_kind_check CHECK (kind IN ('app', 'screen', 'back', 'tap', 'scan', 'api', 'error', 'msg')),
    CONSTRAINT ui_event_pkey PRIMARY KEY (id),
    CONSTRAINT ui_event_device_id_run_id_seq_key UNIQUE (device_id, run_id, seq),
    CONSTRAINT ui_event_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT ui_event_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT ui_event_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX ui_event_time ON stowmesh.ui_event (occurred_at);

CREATE INDEX ui_event_user ON stowmesh.ui_event (user_id, occurred_at);

CREATE TABLE stowmesh.inbound_line (
    id BIGINT NOT NULL AUTO_INCREMENT,
    order_id BIGINT NOT NULL,
    line_no INTEGER NOT NULL,
    erp_line_id VARCHAR(64),
    erp_item_code VARCHAR(64) NOT NULL,
    item_id BIGINT,
    qty_expected NUMERIC(12, 3) NOT NULL,
    qty_received NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    error_text VARCHAR(1000),
    cancel_reason VARCHAR(500),
    return_reason VARCHAR(20),
    return_condition VARCHAR(20),
    CONSTRAINT inbound_line_line_no_check CHECK (line_no > 0),
    CONSTRAINT inbound_line_qty_expected_check CHECK (qty_expected >= 0 AND qty_expected <= 1000000),
    CONSTRAINT inbound_line_qty_received_check CHECK (qty_received >= 0 AND qty_received <= 1000000),
    CONSTRAINT inbound_line_status_check CHECK (status IN ('open', 'partial', 'complete', 'error', 'cancelled')),
    CONSTRAINT inbound_line_return_condition_check CHECK (return_condition IN ('sellable', 'damaged')),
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE UNIQUE INDEX inbound_line_erp_line ON stowmesh.inbound_line (order_id, erp_line_id);

-- Z36: qty_short = not delivered (final once the order is taken over), not a sum of allocations
CREATE TABLE stowmesh.outbound_line (
    id BIGINT NOT NULL AUTO_INCREMENT,
    order_id BIGINT NOT NULL,
    line_no INTEGER NOT NULL,
    erp_line_id VARCHAR(64) NOT NULL,
    erp_item_code VARCHAR(64) NOT NULL,
    item_id BIGINT,
    qty_ordered NUMERIC(12, 3) NOT NULL,
    qty_allocated NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    qty_picked NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    qty_short NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    error_text VARCHAR(1000),
    cancel_reason VARCHAR(500),
    CONSTRAINT outbound_line_line_no_check CHECK (line_no > 0),
    CONSTRAINT outbound_line_qty_ordered_check CHECK (qty_ordered > 0 AND qty_ordered <= 1000000),
    CONSTRAINT outbound_line_qty_allocated_check CHECK (qty_allocated >= 0 AND qty_allocated <= 1000000),
    CONSTRAINT outbound_line_qty_picked_check CHECK (qty_picked >= 0 AND qty_picked <= 1000000),
    CONSTRAINT outbound_line_qty_short_check CHECK (qty_short >= 0 AND qty_short <= 1000000),
    CONSTRAINT outbound_line_status_check CHECK (status IN ('open', 'allocated', 'short', 'picked', 'error', 'cancelled')),
    note VARCHAR(1000),
    short_reason VARCHAR(20),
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX outbound_line_item ON stowmesh.outbound_line (item_id);

-- V-D2 (docs/decisions.md): order part = order × picking area (zone.pick_area) × picker; parcels of the part V-D3.
CREATE TABLE stowmesh.order_part (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    outbound_order_id BIGINT NOT NULL,
    pick_area VARCHAR(40),
    picker_id INTEGER NOT NULL,
    started_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT order_part_pkey PRIMARY KEY (id),
    CONSTRAINT order_part_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT order_part_picker_id_fkey FOREIGN KEY(picker_id) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX order_part_order ON stowmesh.order_part (outbound_order_id);

CREATE TABLE stowmesh.parcel (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    sscc CHAR(18) NOT NULL,
    outbound_order_id BIGINT,
    shipment_id BIGINT,
    order_part_id BIGINT,
    parcel_type_code VARCHAR(20),
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    cancel_reason VARCHAR(500),
    tracking_no VARCHAR(64),
    carrier_code VARCHAR(20),
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    closed_at DATETIME(6),
    shipped_at DATETIME(6),
    cancelled_at DATETIME(6),
    handover_request_id BIGINT,
    CONSTRAINT parcel_status_check CHECK (status IN ('open', 'closed', 'shipped', 'cancelled')),
    CONSTRAINT parcel_pkey PRIMARY KEY (id),
    CONSTRAINT parcel_order_part_id_fkey FOREIGN KEY(order_part_id) REFERENCES stowmesh.order_part (id),
    CONSTRAINT parcel_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT parcel_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT parcel_shipment_id_warehouse_id_fkey FOREIGN KEY(shipment_id, warehouse_id) REFERENCES stowmesh.shipment (id, warehouse_id),
    CONSTRAINT parcel_ck6 CHECK ((CASE WHEN outbound_order_id IS NULL THEN 0 ELSE 1 END + CASE WHEN shipment_id IS NULL THEN 0 ELSE 1 END) = 1),
    CONSTRAINT parcel_ck1 CHECK (sscc REGEXP '^[0-9]{18}$'),
    CONSTRAINT parcel_ck2 CHECK (((closed_at IS NOT NULL) AND (status IN ('closed', 'shipped'))) OR (NOT (closed_at IS NOT NULL) AND NOT (status IN ('closed', 'shipped')))),
    CONSTRAINT parcel_ck3 CHECK (((shipped_at IS NOT NULL) AND (status = 'shipped')) OR (NOT (shipped_at IS NOT NULL) AND NOT (status = 'shipped'))),
    CONSTRAINT parcel_ck4 CHECK (((cancelled_at IS NOT NULL) AND (status = 'cancelled')) OR (NOT (cancelled_at IS NOT NULL) AND NOT (status = 'cancelled'))),
    CONSTRAINT parcel_ck5 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT parcel_sscc_key UNIQUE (sscc),
    CONSTRAINT parcel_parcel_type_code_fkey FOREIGN KEY(parcel_type_code) REFERENCES stowmesh.parcel_type (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX parcel_order ON stowmesh.parcel (outbound_order_id);

CREATE INDEX parcel_shipment ON stowmesh.parcel (shipment_id);

-- Parcel check (docs/decisions.md, V-C1): the picker rescans a parcel blind (items only / with count), on their own or
-- when the office asks; a difference is only a warning (neither stock nor ERP change), shipping is blocked by the setting parcel_check_block.
CREATE TABLE stowmesh.parcel_check (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    parcel_id BIGINT NOT NULL,
    mode VARCHAR(10) NOT NULL,
    status VARCHAR(20) DEFAULT 'assigned' NOT NULL,
    assigned_to INTEGER,
    created_by INTEGER NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    note VARCHAR(500),
    checked_by INTEGER,
    checked_at DATETIME(6),
    result LONGTEXT,
    resolved_by INTEGER,
    resolved_at DATETIME(6),
    resolve_note VARCHAR(500),
    CONSTRAINT parcel_check_mode_check CHECK (mode IN ('items', 'qty')),
    CONSTRAINT parcel_check_status_check CHECK (status IN ('assigned', 'ok', 'diff', 'resolved', 'cancelled')),
    CONSTRAINT parcel_check_pkey PRIMARY KEY (id),
    CONSTRAINT parcel_check_ck1 CHECK (status IN ('assigned', 'cancelled') OR (checked_by IS NOT NULL AND checked_at IS NOT NULL)),
    CONSTRAINT parcel_check_parcel_id_warehouse_id_fkey FOREIGN KEY(parcel_id, warehouse_id) REFERENCES stowmesh.parcel (id, warehouse_id),
    CONSTRAINT parcel_check_assigned_to_fkey FOREIGN KEY(assigned_to) REFERENCES stowmesh.app_user (id),
    CONSTRAINT parcel_check_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT parcel_check_checked_by_fkey FOREIGN KEY(checked_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT parcel_check_resolved_by_fkey FOREIGN KEY(resolved_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX parcel_check_parcel ON stowmesh.parcel_check (parcel_id);

CREATE INDEX parcel_check_open ON stowmesh.parcel_check (warehouse_id, status);

-- Z86: new goods — the picker captures goods the warehouse does not know (photos, maker's barcode, our label, count,
-- optionally a place); stock does not change until the office handles it (item + code + photos, with a place a receipt).
CREATE TABLE stowmesh.new_goods (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    status VARCHAR(10) DEFAULT 'waiting' NOT NULL,
    barcode VARCHAR(64),
    tag_code VARCHAR(20),
    qty NUMERIC(12, 3) NOT NULL,
    location_id BIGINT,
    note VARCHAR(500),
    created_by INTEGER NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    item_id BIGINT,
    receipt_id BIGINT,
    resolved_by INTEGER,
    resolved_at DATETIME(6),
    resolve_note VARCHAR(500),
    CONSTRAINT new_goods_status_check CHECK (status IN ('waiting', 'done', 'rejected')),
    CONSTRAINT new_goods_qty_check CHECK (qty > 0 AND qty <= 1000000),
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX new_goods_open ON stowmesh.new_goods (warehouse_id, status, barcode);

CREATE TABLE stowmesh.new_goods_photo (
    new_goods_id BIGINT NOT NULL,
    seq SMALLINT NOT NULL,
    content_type VARCHAR(20) NOT NULL,
    data LONGBLOB NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 CHAR(64) NOT NULL,
    CONSTRAINT new_goods_photo_pkey PRIMARY KEY (new_goods_id, seq),
    CONSTRAINT new_goods_photo_ck1 CHECK (seq BETWEEN 1 AND 5),
    CONSTRAINT new_goods_photo_ck2 CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp')),
    CONSTRAINT new_goods_photo_ck3 CHECK (size_bytes BETWEEN 1 AND 5000000),
    CONSTRAINT new_goods_photo_new_goods_id_fkey FOREIGN KEY(new_goods_id) REFERENCES stowmesh.new_goods (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- riadené zaskladnenie (Z91): miesto plné pre artikel
CREATE TABLE stowmesh.putaway_full (
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    qty_at_mark NUMERIC(15, 3) NOT NULL,
    marked_by INTEGER NOT NULL,
    marked_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT putaway_full_qty_at_mark_check CHECK (qty_at_mark >= 0),
    CONSTRAINT putaway_full_pkey PRIMARY KEY (location_id, item_id),
    CONSTRAINT putaway_full_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT putaway_full_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT putaway_full_marked_by_fkey FOREIGN KEY(marked_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- review v19 M3: an empty place suggested to an item is held for it a while (setting putaway_reserve_min) — another
-- item does not get it meanwhile, so two workers putting away at once do not get the same empty place
CREATE TABLE stowmesh.putaway_reserve (
    location_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    item_id BIGINT NOT NULL,
    reserved_by INTEGER NOT NULL,
    expires_at DATETIME(6) NOT NULL,
    CONSTRAINT putaway_reserve_pkey PRIMARY KEY (location_id),
    CONSTRAINT putaway_reserve_warehouse_id_item_id_key UNIQUE (warehouse_id, item_id),
    CONSTRAINT putaway_reserve_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT putaway_reserve_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT putaway_reserve_reserved_by_fkey FOREIGN KEY(reserved_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- B1 variant 3 (AI review v19 #2): putaway zones — the first active rule of the warehouse (by seq) whose every given
-- criterion fits the item (category, ABC class by picks, volume and weight of a piece) sends it to an empty place of the
-- zone; no rule fits = the suggestion as without zones
CREATE TABLE stowmesh.putaway_zone_rule (
    id INTEGER NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    seq SMALLINT NOT NULL,
    zone_id INTEGER,
    space_id INTEGER,
    category VARCHAR(40),
    abc CHAR(1),
    min_volume_l NUMERIC(10, 3),
    max_volume_l NUMERIC(10, 3),
    min_weight_kg NUMERIC(10, 3),
    max_weight_kg NUMERIC(10, 3),
    is_active BOOLEAN DEFAULT true NOT NULL,
    CONSTRAINT putaway_zone_rule_seq_check CHECK (seq BETWEEN 1 AND 9999),
    CONSTRAINT putaway_zone_rule_abc_check CHECK (abc IN ('A', 'B', 'C')),
    CONSTRAINT putaway_zone_rule_min_volume_l_check CHECK (min_volume_l >= 0),
    CONSTRAINT putaway_zone_rule_max_volume_l_check CHECK (max_volume_l >= 0),
    CONSTRAINT putaway_zone_rule_min_weight_kg_check CHECK (min_weight_kg >= 0),
    CONSTRAINT putaway_zone_rule_max_weight_kg_check CHECK (max_weight_kg >= 0),
    CONSTRAINT putaway_zone_rule_pkey PRIMARY KEY (id),
    CONSTRAINT putaway_zone_rule_warehouse_id_seq_key UNIQUE (warehouse_id, seq),
    CONSTRAINT putaway_zone_rule_target_check CHECK ((zone_id IS NULL AND space_id IS NOT NULL) OR (zone_id IS NOT NULL AND space_id IS NULL)),
    CONSTRAINT putaway_zone_rule_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT putaway_zone_rule_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z88: label printers of a warehouse (ZPL over TCP, address host:port, port 9100 by default)
CREATE TABLE stowmesh.printer (
    id INTEGER NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    address VARCHAR(200) NOT NULL,
    dpi SMALLINT DEFAULT '203' NOT NULL,
    is_active BOOLEAN DEFAULT true NOT NULL,
    CONSTRAINT printer_dpi_check CHECK (dpi IN (203, 300, 600)),
    CONSTRAINT printer_pkey PRIMARY KEY (id),
    CONSTRAINT printer_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT printer_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z88: label templates of a warehouse (JSON of blocks, stowmesh/label_layout.py): code = the template, kind = the data
-- it prints (parcel, item, location, tag); code = kind replaces the built-in one, other codes are further variants
-- chosen by "match" in the body (e.g. by carrier or channel) or by template_code when printing
CREATE TABLE stowmesh.label_template (
    warehouse_id SMALLINT NOT NULL,
    code VARCHAR(30) NOT NULL,
    kind VARCHAR(20) NOT NULL,
    body LONGTEXT NOT NULL,
    updated_by INTEGER NOT NULL,
    updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT label_template_kind_check CHECK (kind IN ('parcel', 'item', 'location', 'tag')),
    CONSTRAINT label_template_pkey PRIMARY KEY (warehouse_id, code),
    CONSTRAINT label_template_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT label_template_updated_by_fkey FOREIGN KEY(updated_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z88: print job - ZPL made in the step's transaction, sent to the printer after the commit (a failed one again)
CREATE TABLE stowmesh.print_job (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    printer_id INTEGER,
    kind VARCHAR(20) NOT NULL,
    template_code VARCHAR(30),
    outbound_order_id BIGINT,
    label_count INTEGER NOT NULL,
    body LONGTEXT NOT NULL,
    status VARCHAR(10) DEFAULT 'queued' NOT NULL,
    tries SMALLINT DEFAULT '0' NOT NULL,
    error VARCHAR(500),
    created_by INTEGER NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    sent_at DATETIME(6),
    claimed_at DATETIME(6),
    claimed_by VARCHAR(100),
    dpi INTEGER,
    CONSTRAINT print_job_kind_check CHECK (kind IN ('parcel', 'item', 'location', 'tag', 'carrier')),
    CONSTRAINT print_job_label_count_check CHECK (label_count BETWEEN 1 AND 1000),
    CONSTRAINT print_job_status_check CHECK (status IN ('queued', 'sending', 'sent', 'failed')),
    CONSTRAINT print_job_pkey PRIMARY KEY (id),
    CONSTRAINT print_job_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT print_job_printer_id_fkey FOREIGN KEY(printer_id) REFERENCES stowmesh.printer (id),
    CONSTRAINT print_job_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT print_job_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX print_job_status ON stowmesh.print_job (status, id);

CREATE INDEX print_job_order ON stowmesh.print_job (outbound_order_id);

-- Z88: a parcel code (SSCC) printed by the system from sscc_seq - the label of an order opens a parcel only of that order
CREATE TABLE stowmesh.parcel_label (
    sscc CHAR(18) NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    outbound_order_id BIGINT,
    print_job_id BIGINT NOT NULL,
    CONSTRAINT parcel_label_pkey PRIMARY KEY (sscc),
    CONSTRAINT parcel_label_print_job_id_fkey FOREIGN KEY(print_job_id) REFERENCES stowmesh.print_job (id),
    CONSTRAINT parcel_label_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX parcel_label_order ON stowmesh.parcel_label (outbound_order_id);

-- Z89: carriers of a warehouse (stowmesh/carriers.py): adapter = the connection (manual, test, later dpd_sk ...), config =
-- its JSON without secrets (a secret is read from the environment variable named in *_env), rules = JSON list of
-- "match" objects - the first active carrier by priority with a holding rule takes an order the ERP sent no carrier for
CREATE TABLE stowmesh.carrier (
    warehouse_id SMALLINT NOT NULL,
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    adapter VARCHAR(20) NOT NULL,
    config LONGTEXT NOT NULL,
    rules LONGTEXT NOT NULL,
    priority SMALLINT DEFAULT '100' NOT NULL,
    label_on VARCHAR(10) DEFAULT 'pack' NOT NULL,
    printer_id INTEGER,
    is_active BOOLEAN DEFAULT true NOT NULL,
    CONSTRAINT carrier_label_on_check CHECK (label_on IN ('pack', 'manual')),
    CONSTRAINT carrier_pkey PRIMARY KEY (warehouse_id, code),
    CONSTRAINT carrier_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT carrier_printer_id_fkey FOREIGN KEY(printer_id) REFERENCES stowmesh.printer (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z89: a call to a carrier made in the step's transaction and done after the commit (create = shipment with tracking
-- numbers and labels, cancel, close_day = handover list); a failed one stays failed and the scheduler tries again
CREATE TABLE stowmesh.carrier_request (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    carrier_code VARCHAR(20) NOT NULL,
    action VARCHAR(10) NOT NULL,
    outbound_order_id BIGINT,
    parcels LONGTEXT NOT NULL,
    status VARCHAR(10) DEFAULT 'queued' NOT NULL,
    tries SMALLINT DEFAULT '0' NOT NULL,
    error VARCHAR(500),
    result LONGTEXT,
    created_by INTEGER NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    done_at DATETIME(6),
    claimed_at DATETIME(6),
    claimed_by VARCHAR(100),
    CONSTRAINT carrier_request_action_check CHECK (action IN ('create', 'cancel', 'close_day')),
    CONSTRAINT carrier_request_status_check CHECK (status IN ('queued', 'sending', 'done', 'failed')),
    CONSTRAINT carrier_request_pkey PRIMARY KEY (id),
    CONSTRAINT carrier_request_carrier_fkey FOREIGN KEY(warehouse_id, carrier_code) REFERENCES stowmesh.carrier (warehouse_id, code),
    CONSTRAINT carrier_request_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT carrier_request_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX carrier_request_status ON stowmesh.carrier_request (status, id);

CREATE INDEX carrier_request_order ON stowmesh.carrier_request (outbound_order_id);

-- Z35: lot = receipt line × receipt part; it is allocated only after ERP confirms (erp_confirmed_at).
-- A lot without a part (opening stock Z26, counting surplus) needs no confirmation.
CREATE TABLE stowmesh.lot (
    id BIGINT NOT NULL AUTO_INCREMENT,
    item_id BIGINT NOT NULL,
    inbound_line_id BIGINT,
    receipt_part_id BIGINT,
    erp_confirmed_at DATETIME(6),
    received_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    fifo_date DATE DEFAULT (CURRENT_DATE) NOT NULL,
    best_before DATE,
    attrs LONGTEXT DEFAULT '{}' NOT NULL,
    damaged BOOLEAN DEFAULT false NOT NULL,
    CONSTRAINT lot_pkey PRIMARY KEY (id),
    CONSTRAINT lot_attrs_json CHECK (JSON_VALID(attrs) AND JSON_TYPE(attrs) = 'OBJECT'),
    CONSTRAINT lot_id_item_id_key UNIQUE (id, item_id),
    CONSTRAINT lot_ck1 CHECK (receipt_part_id IS NULL OR inbound_line_id IS NOT NULL),
    CONSTRAINT lot_ck2 CHECK (erp_confirmed_at IS NULL OR receipt_part_id IS NOT NULL),
    CONSTRAINT lot_inbound_line_id_item_id_fkey FOREIGN KEY(inbound_line_id, item_id) REFERENCES stowmesh.inbound_line (id, item_id),
    CONSTRAINT lot_receipt_part_id_fkey FOREIGN KEY(receipt_part_id) REFERENCES stowmesh.receipt_part (id),
    CONSTRAINT lot_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX lot_inbound_line ON stowmesh.lot (inbound_line_id);

-- receipt_part_id first: confirming a receipt part (UPDATE lot ... WHERE receipt_part_id) would otherwise scan the whole table
-- PG: (receipt_part_id, inbound_line_id, best_before, damaged) NULLS NOT DISTINCT WHERE receipt_part_id IS NOT NULL
ALTER TABLE stowmesh.lot ADD COLUMN part_best_before DATE AS (CASE WHEN receipt_part_id IS NOT NULL THEN COALESCE(best_before, DATE '1000-01-01') END) VIRTUAL INVISIBLE;

CREATE UNIQUE INDEX lot_part ON stowmesh.lot (receipt_part_id, inbound_line_id, part_best_before, damaged);

-- docs/behaviour.md 3.5: picking rules. A change = a new set (rule_set) all at once; the old one gets valid_to.
-- Rows do not change, a run remembers the rule it was made with.
CREATE TABLE stowmesh.pick_rule (
    id INTEGER NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    rule_set INTEGER NOT NULL,
    seq SMALLINT NOT NULL,
    name VARCHAR(100) NOT NULL,
    conditions LONGTEXT DEFAULT '{}' NOT NULL,
    method VARCHAR(20) NOT NULL,
    params LONGTEXT DEFAULT '{}' NOT NULL,
    valid_from DATETIME(6) NOT NULL,
    valid_to DATETIME(6),
    reason VARCHAR(500) NOT NULL,
    created_by INTEGER,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT pick_rule_rule_set_check CHECK (rule_set >= 1),
    CONSTRAINT pick_rule_seq_check CHECK (seq >= 1),
    CONSTRAINT pick_rule_method_check CHECK (method IN ('discrete', 'cluster', 'batch')),
    CONSTRAINT pick_rule_pkey PRIMARY KEY (id),
    CONSTRAINT pick_rule_conditions_json CHECK (JSON_VALID(conditions) AND JSON_TYPE(conditions) = 'OBJECT'),
    CONSTRAINT pick_rule_params_json CHECK (JSON_VALID(params) AND JSON_TYPE(params) = 'OBJECT'),
    CONSTRAINT pick_rule_warehouse_id_rule_set_seq_key UNIQUE (warehouse_id, rule_set, seq),
    CONSTRAINT pick_rule_ck1 CHECK (valid_to IS NULL OR valid_to >= valid_from),
    CONSTRAINT pick_rule_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT pick_rule_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- docs/behaviour.md 3.5: run = work of one picker (tasks in route order). after_run_id: step-by-step split by area —
-- the run can be taken only when the previous part is done.
CREATE TABLE stowmesh.pick_run (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    wave_id BIGINT NOT NULL,
    rule_id INTEGER,
    method VARCHAR(20) NOT NULL,
    zone_id INTEGER,
    space_id INTEGER,
    part_no SMALLINT,
    after_run_id BIGINT,
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    cancel_reason VARCHAR(500),
    assigned_to INTEGER,
    travel_mode VARCHAR(100),
    slots SMALLINT,
    cart_type_code VARCHAR(20),
    cart_location_id BIGINT,
    sort_location_id BIGINT,
    merge_location_id BIGINT,
    priority SMALLINT DEFAULT '50' NOT NULL,
    due_at DATETIME(6),
    planned_m NUMERIC(12, 1),
    planned_s NUMERIC(12, 1),
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    started_at DATETIME(6),
    last_seen_at DATETIME(6),
    cart_dropped_at DATETIME(6),
    done_at DATETIME(6),
    CONSTRAINT pick_run_method_check CHECK (method IN ('discrete', 'cluster', 'batch')),
    CONSTRAINT pick_run_part_no_check CHECK (part_no >= 1),
    CONSTRAINT pick_run_status_check CHECK (status IN ('open', 'assigned', 'in_progress', 'done', 'cancelled')),
    CONSTRAINT pick_run_slots_check CHECK (slots >= 1),
    CONSTRAINT pick_run_priority_check CHECK (priority BETWEEN 0 AND 100),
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX pick_run_wave ON stowmesh.pick_run (wave_id);

CREATE INDEX pick_run_live ON stowmesh.pick_run (warehouse_id, status, priority DESC);

CREATE INDEX pick_run_assigned ON stowmesh.pick_run (assigned_to);

-- docs/behaviour.md 3.5: where a picker may take runs (no row = everywhere)
CREATE TABLE stowmesh.work_scope (
    id INTEGER NOT NULL AUTO_INCREMENT,
    user_id INTEGER NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    zone_id INTEGER,
    space_id INTEGER,
    CONSTRAINT work_scope_pkey PRIMARY KEY (id),
    CONSTRAINT work_scope_ck1 CHECK (zone_id IS NOT NULL OR space_id IS NOT NULL),
    CONSTRAINT work_scope_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT work_scope_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id) ON DELETE CASCADE,
    CONSTRAINT work_scope_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT work_scope_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX work_scope_user ON stowmesh.work_scope (user_id, warehouse_id);

-- Z10: move without a required reason
CREATE TABLE stowmesh.task (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    kind VARCHAR(20) NOT NULL,
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    cancel_reason VARCHAR(500),
    priority SMALLINT DEFAULT '50' NOT NULL,
    reason VARCHAR(500),
    item_id BIGINT,
    from_location_id BIGINT,
    from_parcel_id BIGINT,
    to_location_id BIGINT,
    qty NUMERIC(12, 3),
    qty_done NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    outbound_order_id BIGINT,
    outbound_line_id BIGINT,
    inbound_line_id BIGINT,
    count_id BIGINT,
    assigned_to INTEGER,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    done_at DATETIME(6),
    later_at DATETIME(6),
    pick_run_id BIGINT,
    stop_seq INTEGER,
    slot_no SMALLINT,
    CONSTRAINT task_kind_check CHECK (kind IN ('pick', 'putaway', 'move', 'replenish', 'count', 'return')),
    CONSTRAINT task_status_check CHECK (status IN ('open', 'assigned', 'in_progress', 'done', 'cancelled')),
    CONSTRAINT task_qty_check CHECK (qty >= 0 AND qty <= 1000000),
    CONSTRAINT task_qty_done_check CHECK (qty_done >= 0 AND qty_done <= 1000000),
    CONSTRAINT task_slot_no_check CHECK (slot_no >= 1),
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX task_run ON stowmesh.task (pick_run_id);

CREATE INDEX task_assigned ON stowmesh.task (assigned_to);

CREATE INDEX task_open ON stowmesh.task (warehouse_id, kind, priority DESC);

-- pick task = work on an order line (Z39): at most one live per line
-- PG: (outbound_line_id) WHERE kind = 'pick' AND status IN ('open', 'assigned', 'in_progress')
ALTER TABLE stowmesh.task ADD COLUMN live_pick_line_id BIGINT AS (CASE WHEN kind = 'pick' AND status IN ('open', 'assigned', 'in_progress') THEN outbound_line_id END) VIRTUAL INVISIBLE;

CREATE UNIQUE INDEX task_pick_line ON stowmesh.task (live_pick_line_id);

-- Z33: move_seq is raised by every change of qty (not by allocation) — Σ move_seq of rows (location, item) = content version.
-- Z31/E12: a tag holds only its item (tag_item_id + composite FK to location).
-- docs/behaviour.md 3.5: in a shared parcel of a shipment (parcel.shipment_id) the stock row carries the order (outbound_order_id).
CREATE TABLE stowmesh.stock (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    item_id BIGINT NOT NULL,
    lot_id BIGINT NOT NULL,
    location_id BIGINT,
    parcel_id BIGINT,
    outbound_order_id BIGINT,
    tag_item_id BIGINT,
    hold_code VARCHAR(20),
    held_at DATETIME(6),
    held_by INTEGER,
    qty NUMERIC(12, 3) NOT NULL,
    allocated_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    move_seq BIGINT DEFAULT '1' NOT NULL,
    version INTEGER DEFAULT '1' NOT NULL,
    updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    place_location_id BIGINT AS (COALESCE(location_id, 0)) VIRTUAL INVISIBLE,
    place_parcel_id BIGINT AS (COALESCE(parcel_id, 0)) VIRTUAL INVISIBLE,
    place_hold_code VARCHAR(20) AS (COALESCE(hold_code, '')) VIRTUAL INVISIBLE,
    place_order_id BIGINT AS (COALESCE(outbound_order_id, 0)) VIRTUAL INVISIBLE,
    CONSTRAINT stock_qty_check CHECK (qty >= 0 AND qty <= 1000000),
    CONSTRAINT stock_allocated_qty_check CHECK (allocated_qty >= 0 AND allocated_qty <= 1000000),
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
    -- PG: UNIQUE NULLS NOT DISTINCT — MariaDB treats NULLs in a unique key as different, so generated columns without NULL
    CONSTRAINT stock_place_key UNIQUE (place_location_id, place_parcel_id, lot_id, place_hold_code, place_order_id),
    CONSTRAINT stock_hold_code_fkey FOREIGN KEY(hold_code) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT stock_held_by_fkey FOREIGN KEY(held_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX stock_item ON stowmesh.stock (item_id);

CREATE INDEX stock_parcel ON stowmesh.stock (parcel_id);

-- snapshot (location, item) when a count is assigned and when it ends (Z3, Z33)
CREATE INDEX stock_location_item ON stowmesh.stock (location_id, item_id);

CREATE TABLE stowmesh.allocation (
    id BIGINT NOT NULL AUTO_INCREMENT,
    outbound_line_id BIGINT NOT NULL,
    order_id BIGINT NOT NULL,
    stock_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    task_id BIGINT,
    qty NUMERIC(12, 3) NOT NULL,
    picked_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    short_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    cancel_reason VARCHAR(500),
    expires_at DATETIME(6),
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    created_by INTEGER,
    CONSTRAINT allocation_qty_check CHECK (qty > 0 AND qty <= 1000000),
    CONSTRAINT allocation_picked_qty_check CHECK (picked_qty >= 0 AND picked_qty <= 1000000),
    CONSTRAINT allocation_short_qty_check CHECK (short_qty >= 0 AND short_qty <= 1000000),
    CONSTRAINT allocation_status_check CHECK (status IN ('open', 'done', 'cancelled')),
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX allocation_age ON stowmesh.allocation (created_at);

CREATE INDEX allocation_task ON stowmesh.allocation (task_id);

CREATE INDEX allocation_line ON stowmesh.allocation (outbound_line_id);

CREATE INDEX allocation_stock ON stowmesh.allocation (stock_id);

-- Z1: without approval (planned → counting → closed)
CREATE TABLE stowmesh.count_doc (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    kind VARCHAR(20) NOT NULL,
    status VARCHAR(20) DEFAULT 'planned' NOT NULL,
    cancel_reason VARCHAR(500),
    source_allocation_id BIGINT,
    planned_for DATE,
    created_by INTEGER,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    closed_at DATETIME(6),
    CONSTRAINT count_doc_kind_check CHECK (kind IN ('cyclic', 'adhoc', 'short_pick', 'recount', 'pick_count')),
    CONSTRAINT count_doc_status_check CHECK (status IN ('planned', 'counting', 'closed', 'cancelled')),
    CONSTRAINT count_doc_pkey PRIMARY KEY (id),
    CONSTRAINT count_doc_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT count_doc_ck1 CHECK (kind <> 'short_pick' OR source_allocation_id IS NOT NULL),
    CONSTRAINT count_doc_ck2 CHECK ((status = 'closed') = (closed_at IS NOT NULL)),
    CONSTRAINT count_doc_ck3 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT count_doc_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT count_doc_source_allocation_id_fkey FOREIGN KEY(source_allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT count_doc_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Counting round of a location (Z4: every round has its own identity). Z7: a location of the own warehouse.
-- Z19: scope whole location / one item. Z32: a tag in a round = row with parent_id to the parent's round.
-- Z2: a location (also a tag) has at most one round in the state counting at a time.
CREATE TABLE stowmesh.count_location (
    id BIGINT NOT NULL AUTO_INCREMENT,
    count_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    location_kind VARCHAR(20) NOT NULL,
    parent_id BIGINT,
    scope VARCHAR(10) DEFAULT 'full' NOT NULL,
    item_id BIGINT,
    status VARCHAR(20) DEFAULT 'pending' NOT NULL,
    cancel_reason VARCHAR(500),
    started_at DATETIME(6),
    counted_by INTEGER,
    done_at DATETIME(6),
    CONSTRAINT count_location_scope_check CHECK (scope IN ('full', 'item')),
    CONSTRAINT count_location_status_check CHECK (status IN ('pending', 'counting', 'done', 'incomplete', 'cancelled')),
    CONSTRAINT count_location_pkey PRIMARY KEY (id),
    CONSTRAINT count_location_ck1 CHECK ((status IN ('done', 'incomplete')) = (done_at IS NOT NULL)),
    CONSTRAINT count_location_ck2 CHECK ((scope = 'item') = (item_id IS NOT NULL)),
    CONSTRAINT count_location_ck3 CHECK ((location_kind = 'tag') = (parent_id IS NOT NULL)),
    CONSTRAINT count_location_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT count_location_ck5 CHECK (status IN ('pending', 'cancelled') OR started_at IS NOT NULL),
    CONSTRAINT count_location_count_id_warehouse_id_fkey FOREIGN KEY(count_id, warehouse_id) REFERENCES stowmesh.count_doc (id, warehouse_id),
    CONSTRAINT count_location_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT count_location_location_id_location_kind_fkey FOREIGN KEY(location_id, location_kind) REFERENCES stowmesh.location (id, kind),
    CONSTRAINT count_location_parent_id_fkey FOREIGN KEY(parent_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT count_location_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT count_location_counted_by_fkey FOREIGN KEY(counted_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- PG: (location_id) WHERE status = 'counting'
ALTER TABLE stowmesh.count_location ADD COLUMN counting_location_id BIGINT AS (CASE WHEN status = 'counting' THEN location_id END) VIRTUAL INVISIBLE;

CREATE UNIQUE INDEX count_location_active ON stowmesh.count_location (counting_location_id);

CREATE INDEX count_location_coverage ON stowmesh.count_location (location_id, done_at DESC);

CREATE INDEX count_location_place ON stowmesh.count_location (location_id, status);

CREATE INDEX count_location_doc ON stowmesh.count_location (count_id);

-- with the status: SQL Server otherwise may read, and lock, every place being counted (review v22 A16)
CREATE INDEX count_location_tags ON stowmesh.count_location (parent_id, status);

-- Z18, Z20, Z33: current total of the item in the round; snapshot (quantity and content version) of the last entry
CREATE TABLE stowmesh.count_entry (
    id BIGINT NOT NULL AUTO_INCREMENT,
    count_location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    qty_counted NUMERIC(15, 3) DEFAULT '0' NOT NULL,
    entries INTEGER DEFAULT '0' NOT NULL,
    edits INTEGER DEFAULT '0' NOT NULL,
    expected_qty NUMERIC(15, 3),
    expected_ver BIGINT,
    first_ver BIGINT,
    needs_recount BOOLEAN DEFAULT false NOT NULL,
    entered_by INTEGER,
    entered_at DATETIME(6),
    check_qty NUMERIC(15, 3),
    check_by INTEGER,
    outcome VARCHAR(10),
    recount_location_id BIGINT,
    CONSTRAINT count_entry_qty_counted_check CHECK (qty_counted >= 0),
    CONSTRAINT count_entry_entries_check CHECK (entries >= 0),
    CONSTRAINT count_entry_edits_check CHECK (edits >= 0),
    CONSTRAINT count_entry_check_qty_check CHECK (check_qty >= 0),
    CONSTRAINT count_entry_outcome_check CHECK (outcome IN ('skipped', 'uncertain')),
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX count_entry_recount ON stowmesh.count_entry (recount_location_id);

-- Z18: every entry (immutable)
CREATE TABLE stowmesh.count_entry_log (
    id BIGINT NOT NULL AUTO_INCREMENT,
    count_entry_id BIGINT NOT NULL,
    mode VARCHAR(10) NOT NULL,
    qty NUMERIC(15, 3) NOT NULL,
    from_qty NUMERIC(15, 3) NOT NULL,
    to_qty NUMERIC(15, 3) NOT NULL,
    expected_qty NUMERIC(15, 3) NOT NULL,
    expected_ver BIGINT NOT NULL,
    moved_between BOOLEAN DEFAULT false NOT NULL,
    user_id INTEGER NOT NULL,
    device_id INTEGER,
    session_id BIGINT,
    client_step_id UUID,
    entered_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT count_entry_log_mode_check CHECK (mode IN ('add', 'set', 'recount', 'check', 'not_found')),
    CONSTRAINT count_entry_log_qty_check CHECK (qty >= 0),
    CONSTRAINT count_entry_log_pkey PRIMARY KEY (id),
    CONSTRAINT count_entry_log_count_entry_id_fkey FOREIGN KEY(count_entry_id) REFERENCES stowmesh.count_entry (id),
    CONSTRAINT count_entry_log_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT count_entry_log_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT count_entry_log_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX count_entry_log_entry ON stowmesh.count_entry_log (count_entry_id);

-- Z5, Z34: immutable record of a difference (report); it does not go to ERP by itself — only in a batch confirmed by a person (Z69)
CREATE TABLE stowmesh.stock_difference (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    count_location_id BIGINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    expected_qty NUMERIC(15, 3) NOT NULL,
    counted_qty NUMERIC(15, 3) NOT NULL,
    delta NUMERIC(15, 3) NOT NULL,
    edited BOOLEAN DEFAULT false NOT NULL,
    held_qty NUMERIC(15, 3) DEFAULT '0' NOT NULL,
    deferred_qty NUMERIC(15, 3) DEFAULT '0' NOT NULL,
    user_id INTEGER NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT stock_difference_delta_check CHECK (delta <> 0),
    CONSTRAINT stock_difference_held_qty_check CHECK (held_qty >= 0),
    CONSTRAINT stock_difference_deferred_qty_check CHECK (deferred_qty >= 0),
    CONSTRAINT stock_difference_pkey PRIMARY KEY (id),
    CONSTRAINT stock_difference_count_location_id_item_id_key UNIQUE (count_location_id, item_id),
    CONSTRAINT stock_difference_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT stock_difference_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_difference_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_difference_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX stock_difference_item ON stowmesh.stock_difference (item_id, created_at);

-- Z5, Z17, Z22, Z25, Z31: an allocation lost its cover → a separate transaction replans (writeoff_qty = shortage to write off)
CREATE TABLE stowmesh.replan_request (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    allocation_id BIGINT,
    writeoff_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    qty NUMERIC(12, 3),
    for_allocation_id BIGINT,
    reason VARCHAR(20) NOT NULL,
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    cancel_reason VARCHAR(500),
    count_id BIGINT,
    created_by INTEGER NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    done_at DATETIME(6),
    CONSTRAINT replan_request_writeoff_qty_check CHECK (writeoff_qty >= 0 AND writeoff_qty <= 1000000),
    CONSTRAINT replan_request_qty_check CHECK (qty > 0 AND qty <= 1000000),
    CONSTRAINT replan_request_reason_check CHECK (reason IN ('count_shortage', 'reserved_by_other', 'not_found', 'tag_moved', 'expired')),
    CONSTRAINT replan_request_status_check CHECK (status IN ('open', 'done', 'cancelled')),
    CONSTRAINT replan_request_pkey PRIMARY KEY (id),
    CONSTRAINT replan_request_ck1 CHECK ((status = 'open') = (done_at IS NULL)),
    CONSTRAINT replan_request_ck2 CHECK (reason <> 'count_shortage' OR (writeoff_qty > 0 AND count_id IS NOT NULL)),
    CONSTRAINT replan_request_ck3 CHECK (reason NOT IN ('reserved_by_other', 'not_found', 'tag_moved', 'expired') OR allocation_id IS NOT NULL),
    CONSTRAINT replan_request_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT replan_request_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT replan_request_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT replan_request_allocation_id_fkey FOREIGN KEY(allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT replan_request_for_allocation_id_fkey FOREIGN KEY(for_allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT replan_request_count_id_fkey FOREIGN KEY(count_id) REFERENCES stowmesh.count_doc (id),
    CONSTRAINT replan_request_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX replan_request_open ON stowmesh.replan_request (location_id, item_id);

-- Z22, Z37: "Not found" blocks the allocation (location, item); an item not counted is only recorded
CREATE TABLE stowmesh.stock_check (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    reason VARCHAR(20) NOT NULL,
    status VARCHAR(20) DEFAULT 'open' NOT NULL,
    result VARCHAR(20),
    opened_by INTEGER NOT NULL,
    opened_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    count_location_id BIGINT,
    closed_at DATETIME(6),
    CONSTRAINT stock_check_reason_check CHECK (reason IN ('not_found', 'incomplete_count')),
    CONSTRAINT stock_check_status_check CHECK (status IN ('open', 'closed')),
    CONSTRAINT stock_check_result_check CHECK (result IN ('difference', 'was_there', 'superseded')),
    CONSTRAINT stock_check_pkey PRIMARY KEY (id),
    CONSTRAINT stock_check_ck1 CHECK ((status = 'closed') = (closed_at IS NOT NULL AND result IS NOT NULL)),
    CONSTRAINT stock_check_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_check_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_check_opened_by_fkey FOREIGN KEY(opened_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT stock_check_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- PG: (location_id, item_id, reason) WHERE status = 'open'
ALTER TABLE stowmesh.stock_check ADD COLUMN open_location_id BIGINT AS (CASE WHEN status = 'open' THEN location_id END) VIRTUAL INVISIBLE;

CREATE UNIQUE INDEX stock_check_open ON stowmesh.stock_check (open_location_id, item_id, reason);

-- Z30: signals from everyday work (immutable); the suspicion score is computed from them, not stored
CREATE TABLE stowmesh.stock_signal (
    id BIGINT NOT NULL AUTO_INCREMENT,
    occurred_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT,
    kind VARCHAR(30) NOT NULL,
    weight NUMERIC(6, 2) NOT NULL,
    user_id INTEGER,
    device_id INTEGER,
    count_location_id BIGINT,
    client_step_id UUID,
    note VARCHAR(500),
    CONSTRAINT stock_signal_kind_check CHECK (kind IN ('pick_short', 'not_found', 'later_repeated', 'empty_denied', 'low_qty_mismatch', 'found_here', 'inactive_tag_scan', 'wrong_item_scan', 'other_location_pick', 'manual_entry', 'count_difference', 'incomplete_count', 'side_effect')),
    CONSTRAINT stock_signal_weight_check CHECK (weight > 0),
    CONSTRAINT stock_signal_pkey PRIMARY KEY (id),
    CONSTRAINT stock_signal_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_signal_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_signal_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT stock_signal_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT stock_signal_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX stock_signal_location ON stowmesh.stock_signal (location_id, item_id, occurred_at);

CREATE INDEX stock_signal_time ON stowmesh.stock_signal (warehouse_id, occurred_at);

-- Z31: move of a whole tag (changes only location.parent_id; stock and allocations unchanged) — immutable
CREATE TABLE stowmesh.tag_move (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    tag_id BIGINT NOT NULL,
    from_parent_id BIGINT NOT NULL,
    to_parent_id BIGINT NOT NULL,
    count_location_id BIGINT,
    reason VARCHAR(500),
    user_id INTEGER NOT NULL,
    device_id INTEGER,
    session_id BIGINT,
    client_step_id UUID,
    moved_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT tag_move_pkey PRIMARY KEY (id),
    CONSTRAINT tag_move_ck1 CHECK (from_parent_id <> to_parent_id),
    CONSTRAINT tag_move_tag_id_warehouse_id_fkey FOREIGN KEY(tag_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_move_from_parent_id_warehouse_id_fkey FOREIGN KEY(from_parent_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_move_to_parent_id_warehouse_id_fkey FOREIGN KEY(to_parent_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_move_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT tag_move_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT tag_move_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT tag_move_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX tag_move_tag ON stowmesh.tag_move (tag_id, moved_at);

CREATE INDEX tag_move_from ON stowmesh.tag_move (from_parent_id, moved_at);

-- Z64: loan (docs/behaviour.md 3.9) — the stock lies on a location of kind loan, this row records who has it
CREATE TABLE stowmesh.loan (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    loan_no VARCHAR(40) NOT NULL,
    borrower_id INTEGER NOT NULL,
    item_id BIGINT NOT NULL,
    qty NUMERIC(12, 3) NOT NULL,
    returned_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    lost_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL,
    from_location_id BIGINT NOT NULL,
    due_on DATE,
    status VARCHAR(10) NOT NULL,
    note VARCHAR(500),
    created_by INTEGER NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    closed_at DATETIME(6),
    CONSTRAINT loan_qty_check CHECK (qty > 0),
    CONSTRAINT loan_returned_qty_check CHECK (returned_qty >= 0),
    CONSTRAINT loan_lost_qty_check CHECK (lost_qty >= 0),
    CONSTRAINT loan_status_check CHECK (status IN ('open', 'closed')),
    CONSTRAINT loan_pkey PRIMARY KEY (id),
    CONSTRAINT loan_loan_no_key UNIQUE (loan_no),
    CONSTRAINT loan_ck1 CHECK (returned_qty + lost_qty <= qty),
    CONSTRAINT loan_ck2 CHECK ((status = 'closed' AND closed_at IS NOT NULL AND returned_qty + lost_qty = qty) OR (status = 'open' AND closed_at IS NULL AND returned_qty + lost_qty < qty)),
    CONSTRAINT loan_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT loan_borrower_id_fkey FOREIGN KEY(borrower_id) REFERENCES stowmesh.borrower (id),
    CONSTRAINT loan_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT loan_from_location_id_fkey FOREIGN KEY(from_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT loan_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX loan_open_borrower ON stowmesh.loan (borrower_id, due_on);

CREATE INDEX loan_open_item ON stowmesh.loan (item_id, warehouse_id);

CREATE INDEX loan_borrower ON stowmesh.loan (borrower_id, created_at);

-- Z63: issue without an ERP document (docs/behaviour.md 3.9); issue lines = movements issue.
-- erp_system_id NULL = items of an owner without ERP (nothing goes to ERP); loan_id = loss of a lent thing (Z64)
CREATE TABLE stowmesh.stock_issue (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    issue_no VARCHAR(40) NOT NULL,
    reason_code VARCHAR(20) NOT NULL,
    owner_id SMALLINT NOT NULL,
    erp_system_id SMALLINT,
    recipient VARCHAR(200),
    note VARCHAR(500),
    loan_id BIGINT,
    project_id INTEGER,
    created_by INTEGER NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT stock_issue_pkey PRIMARY KEY (id),
    CONSTRAINT stock_issue_loan_id_fkey FOREIGN KEY(loan_id) REFERENCES stowmesh.loan (id),
    CONSTRAINT stock_issue_project_id_fkey FOREIGN KEY(project_id) REFERENCES stowmesh.project (id),
    CONSTRAINT stock_issue_issue_no_key UNIQUE (issue_no),
    CONSTRAINT stock_issue_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT stock_issue_reason_code_fkey FOREIGN KEY(reason_code) REFERENCES stowmesh.issue_reason (code),
    CONSTRAINT stock_issue_owner_id_fkey FOREIGN KEY(owner_id) REFERENCES stowmesh.owner (id),
    CONSTRAINT stock_issue_erp_system_id_owner_id_fkey FOREIGN KEY(erp_system_id, owner_id) REFERENCES stowmesh.erp_system (id, owner_id),
    CONSTRAINT stock_issue_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX stock_issue_created ON stowmesh.stock_issue (warehouse_id, created_at);

CREATE INDEX stock_issue_project ON stowmesh.stock_issue (project_id, created_at);

-- Z82: tag issued still in the original system (import_issued_tags) — if goods with it turn up again, it can be returned
CREATE TABLE stowmesh.tag_issued (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    code VARCHAR(20) NOT NULL,
    item_id BIGINT NOT NULL,
    qty NUMERIC(12, 3) NOT NULL,
    issued_on DATE NOT NULL,
    issued_to VARCHAR(200),
    source VARCHAR(40) NOT NULL,
    imported_by INTEGER NOT NULL,
    imported_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT tag_issued_pkey PRIMARY KEY (id),
    CONSTRAINT tag_issued_qty_check CHECK (qty > 0),
    CONSTRAINT tag_issued_code_key UNIQUE (code),
    CONSTRAINT tag_issued_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT tag_issued_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT tag_issued_imported_by_fkey FOREIGN KEY(imported_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z82: return of an issued tag (tag_return) — an issue from the original system (tag_issued_id) or from Stowmesh
-- (issue_id); cancelling (cancel_tag_return) takes the stock away again, the row stays with the columns cancelled_*
CREATE TABLE stowmesh.tag_return (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    tag_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    lot_id BIGINT NOT NULL,
    qty NUMERIC(12, 3) NOT NULL,
    tag_issued_id BIGINT,
    issue_id BIGINT,
    to_location_id BIGINT NOT NULL,
    user_id INTEGER NOT NULL,
    device_id INTEGER,
    session_id BIGINT,
    client_step_id UUID,
    returned_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    cancelled_by INTEGER,
    cancelled_at DATETIME(6),
    CONSTRAINT tag_return_pkey PRIMARY KEY (id),
    CONSTRAINT tag_return_qty_check CHECK (qty > 0),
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX tag_return_tag ON stowmesh.tag_return (tag_id, returned_at);

CREATE INDEX tag_return_time ON stowmesh.tag_return (warehouse_id, returned_at);

-- Z69: batch of counting differences to ERP (docs/behaviour.md 3.12) — a difference goes to ERP only in a batch a person
-- checks and confirms; confirming writes one message stock.adjusted, cancelling frees the differences for another batch
CREATE TABLE stowmesh.difference_batch (
    id BIGINT NOT NULL AUTO_INCREMENT,
    warehouse_id SMALLINT NOT NULL,
    erp_system_id SMALLINT NOT NULL,
    status VARCHAR(10) NOT NULL,
    note VARCHAR(500),
    cancel_reason VARCHAR(500),
    created_by INTEGER NOT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    confirmed_by INTEGER,
    confirmed_at DATETIME(6),
    CONSTRAINT difference_batch_status_check CHECK (status IN ('draft', 'confirmed', 'cancelled')),
    CONSTRAINT difference_batch_pkey PRIMARY KEY (id),
    CONSTRAINT difference_batch_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT difference_batch_ck2 CHECK ((status = 'confirmed' AND confirmed_at IS NOT NULL AND confirmed_by IS NOT NULL) OR (status <> 'confirmed' AND confirmed_at IS NULL AND confirmed_by IS NULL)),
    CONSTRAINT difference_batch_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT difference_batch_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT difference_batch_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT difference_batch_confirmed_by_fkey FOREIGN KEY(confirmed_by) REFERENCES stowmesh.app_user (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- PG: (warehouse_id, erp_system_id) WHERE status = 'draft'
ALTER TABLE stowmesh.difference_batch ADD COLUMN draft_erp_system_id SMALLINT AS (CASE WHEN status = 'draft' THEN erp_system_id END) VIRTUAL INVISIBLE;

CREATE UNIQUE INDEX difference_batch_draft ON stowmesh.difference_batch (warehouse_id, draft_erp_system_id);

-- Z69: a difference belongs to at most one batch (a cancelled batch deletes its rows); category = e.g. kind of correction document
CREATE TABLE stowmesh.difference_batch_line (
    batch_id BIGINT NOT NULL,
    stock_difference_id BIGINT NOT NULL,
    category VARCHAR(20),
    CONSTRAINT difference_batch_line_pkey PRIMARY KEY (batch_id, stock_difference_id),
    CONSTRAINT difference_batch_line_stock_difference_id_key UNIQUE (stock_difference_id),
    CONSTRAINT difference_batch_line_batch_id_fkey FOREIGN KEY(batch_id) REFERENCES stowmesh.difference_batch (id),
    CONSTRAINT difference_batch_line_stock_difference_id_fkey FOREIGN KEY(stock_difference_id) REFERENCES stowmesh.stock_difference (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Z6: the kind adjust is gone; Z13: reference to an existing stock row of the same lot; Z26: opening;
-- Z35: a receipt and its correction carry the receipt part; Z30: a code typed by hand instead of a scan
CREATE TABLE stowmesh.stock_movement (
    id BIGINT NOT NULL AUTO_INCREMENT,
    occurred_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    kind VARCHAR(20) NOT NULL,
    item_id BIGINT NOT NULL,
    lot_id BIGINT NOT NULL,
    stock_from_id BIGINT,
    stock_to_id BIGINT,
    qty NUMERIC(12, 3) NOT NULL,
    from_location_id BIGINT,
    from_parcel_id BIGINT,
    to_location_id BIGINT,
    to_parcel_id BIGINT,
    from_hold VARCHAR(20),
    to_hold VARCHAR(20),
    reason_code VARCHAR(20),
    outbound_line_id BIGINT,
    allocation_id BIGINT,
    inbound_line_id BIGINT,
    receipt_part_id BIGINT,
    task_id BIGINT,
    count_id BIGINT,
    migration_id BIGINT,
    issue_id BIGINT,
    loan_id BIGINT,
    unit_price NUMERIC(14, 4),
    currency CHAR(3),
    entry_method VARCHAR(10) DEFAULT 'scan' NOT NULL,
    user_id INTEGER NOT NULL,
    device_id INTEGER,
    session_id BIGINT,
    client_step_id UUID,
    client_time DATETIME(6),
    CONSTRAINT stock_movement_kind_check CHECK (kind IN ('receipt', 'unreceive', 'putaway', 'move', 'tag', 'pick', 'unpick', 'ship', 'count', 'hold', 'release', 'return', 'opening', 'issue', 'lend', 'lend_return', 'tag_return')),
    CONSTRAINT stock_movement_qty_check CHECK (qty > 0 AND qty <= 1000000),
    CONSTRAINT stock_movement_entry_method_check CHECK (entry_method IN ('scan', 'manual')),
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
    CONSTRAINT stock_movement_ck12 CHECK (kind NOT IN ('hold', 'release') OR NOT (from_hold <=> to_hold)),
    CONSTRAINT stock_movement_ck13 CHECK ((kind = 'issue') = (issue_id IS NOT NULL)),
    CONSTRAINT stock_movement_ck14 CHECK (kind <> 'issue' OR (from_location_id IS NOT NULL AND to_location_id IS NULL AND to_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck15 CHECK (loan_id IS NULL OR kind IN ('lend', 'lend_return', 'issue')),
    CONSTRAINT stock_movement_ck16 CHECK (kind NOT IN ('lend', 'lend_return') OR (loan_id IS NOT NULL AND from_location_id IS NOT NULL AND to_location_id IS NOT NULL)),
    CONSTRAINT stock_movement_ck17 CHECK (unit_price IS NULL OR (kind = 'issue' AND unit_price >= 0)),
    CONSTRAINT stock_movement_ck18 CHECK ((unit_price IS NULL) = (currency IS NULL)),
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE INDEX stock_movement_stock_from ON stowmesh.stock_movement (stock_from_id);

CREATE INDEX stock_movement_step ON stowmesh.stock_movement (client_step_id);

CREATE INDEX stock_movement_stock_to ON stowmesh.stock_movement (stock_to_id);

CREATE INDEX stock_movement_issue ON stowmesh.stock_movement (issue_id);

CREATE INDEX stock_movement_loan ON stowmesh.stock_movement (loan_id);

CREATE INDEX stock_movement_line ON stowmesh.stock_movement (outbound_line_id);

CREATE INDEX stock_movement_item ON stowmesh.stock_movement (item_id, occurred_at);

CREATE INDEX stock_movement_from_loc ON stowmesh.stock_movement (from_location_id, occurred_at);

CREATE INDEX stock_movement_user_pick ON stowmesh.stock_movement (user_id, occurred_at);

CREATE INDEX stock_movement_to_loc ON stowmesh.stock_movement (to_location_id, occurred_at);

CREATE INDEX stock_movement_part ON stowmesh.stock_movement (receipt_part_id);

ALTER TABLE stowmesh.task ADD CONSTRAINT task_count_id_fkey FOREIGN KEY(count_id) REFERENCES stowmesh.count_doc (id);

CREATE TRIGGER stock_movement_immutable BEFORE UPDATE ON stowmesh.stock_movement FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock_movement is an immutable table (INSERT only)';

CREATE TRIGGER stock_movement_immutable_delete BEFORE DELETE ON stowmesh.stock_movement FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'stock_movement is an immutable table (INSERT only)';

CREATE TRIGGER status_history_immutable BEFORE UPDATE ON stowmesh.status_history FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'status_history is an immutable table (INSERT only)';

CREATE TRIGGER status_history_immutable_delete BEFORE DELETE ON stowmesh.status_history FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'status_history is an immutable table (INSERT only)';

-- Z35: free = on the location, not blocked, from a lot ERP confirmed (or one that needs no confirmation)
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
 GROUP BY s.item_id, s.warehouse_id;

-- E2: rules by kind, zone and route read the parent for a tag
CREATE VIEW stowmesh.location_effective AS
SELECT l.id, l.warehouse_id, l.code, l.kind,
       COALESCE(p.id, l.id)             AS effective_id,
       COALESCE(p.code, l.code)         AS effective_code,
       COALESCE(p.kind, l.kind)         AS effective_kind,
       COALESCE(p.zone_id, l.zone_id)   AS zone_id,
       COALESCE(p.walk_seq, l.walk_seq) AS walk_seq,
       COALESCE(p.space_id, l.space_id) AS space_id,
       CASE WHEN l.is_active AND COALESCE(p.is_active, true) THEN 1 ELSE 0 END AS is_active
  FROM stowmesh.location l
  LEFT JOIN stowmesh.location p ON p.id = l.parent_id;

CREATE VIEW stowmesh.parcel_summary AS
SELECT p.id AS parcel_id, p.sscc, p.outbound_order_id, p.shipment_id, p.status,
       COALESCE(SUM(s.qty), 0)                                         AS units,
       COALESCE(pt.tare_kg, 0) + COALESCE(SUM(s.qty * i.weight_kg), 0) AS weight_kg
  FROM stowmesh.parcel p
  LEFT JOIN stowmesh.parcel_type pt ON pt.code = p.parcel_type_code
  LEFT JOIN stowmesh.stock s ON s.parcel_id = p.id
  LEFT JOIN stowmesh.item  i ON i.id = s.item_id
 GROUP BY p.id, p.sscc, p.outbound_order_id, p.shipment_id, p.status, pt.tare_kg;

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
 GROUP BY l.order_id;

-- R18, Z19: coverage = a whole rack location finished (not counting one item, not a tag)
CREATE VIEW stowmesh.location_last_count AS
SELECT loc.id AS location_id, loc.code, MAX(cl.done_at) AS last_counted_at
  FROM stowmesh.location loc
  LEFT JOIN stowmesh.count_location cl ON cl.location_id = loc.id AND cl.status = 'done' AND cl.scope = 'full'
 WHERE loc.kind <> 'tag'
 GROUP BY loc.id, loc.code;

-- Roles and rights: MariaDB on a hosting does not let the database owner create users or roles — the API runs as the
-- database owner (like PostgreSQL with install(roles=False)); triggers guard that movements and history stay unchanged.

INSERT INTO stowmesh.status_transition (entity, from_status, to_status) VALUES
  ('outbound_order', '*', 'new'),
  ('outbound_order', 'new', 'allocated'),
  ('outbound_order', 'new', 'short'),
  ('outbound_order', 'short', 'allocated'),
  ('outbound_order', 'allocated', 'short'),
  ('outbound_order', 'allocated', 'released'),
  ('outbound_order', 'short', 'released'),
  ('outbound_order', 'released', 'allocated'),
  ('outbound_order', 'released', 'picking'),
  ('outbound_order', 'picking', 'picked'),
  ('outbound_order', 'picked', 'packed'),
  ('outbound_order', 'packed', 'confirmed'),
  ('outbound_order', 'confirmed', 'shipped'),
  ('outbound_order', 'new', 'cancelled'),
  ('outbound_order', 'short', 'cancelled'),
  ('outbound_order', 'allocated', 'cancelled'),
  ('outbound_order', 'released', 'cancelled'),
  ('outbound_order', 'picking', 'cancel_pending'),
  ('outbound_order', 'picked', 'cancel_pending'),
  ('outbound_order', 'packed', 'cancel_pending'),
  ('outbound_order', 'cancel_pending', 'cancelled'),
  ('outbound_line', '*', 'open'),
  ('outbound_line', '*', 'error'),
  ('outbound_line', 'open', 'allocated'),
  ('outbound_line', 'open', 'short'),
  ('outbound_line', 'allocated', 'short'),
  ('outbound_line', 'short', 'allocated'),
  ('outbound_line', 'allocated', 'open'),
  ('outbound_line', 'allocated', 'picked'),
  ('outbound_line', 'short', 'picked'),
  ('outbound_line', 'error', 'open'),
  ('outbound_line', 'open', 'cancelled'),
  ('outbound_line', 'allocated', 'cancelled'),
  ('outbound_line', 'short', 'cancelled'),
  ('outbound_line', 'error', 'cancelled'),
  ('outbound_line', 'picked', 'cancelled'),
  ('allocation', '*', 'open'),
  ('allocation', 'open', 'done'),
  ('allocation', 'open', 'cancelled'),
  ('loan', '*', 'open'),
  ('loan', 'open', 'closed'),
  ('difference_batch', '*', 'draft'),
  ('difference_batch', 'draft', 'confirmed'),
  ('difference_batch', 'draft', 'cancelled'),
  ('inbound_order', '*', 'expected'),
  ('inbound_order', 'expected', 'receiving'),
  ('inbound_order', 'receiving', 'received'),
  ('inbound_order', 'received', 'receiving'),
  ('inbound_order', 'received', 'closed'),
  ('inbound_order', 'closed', 'receiving'),
  ('inbound_order', 'expected', 'cancelled'),
  ('inbound_line', '*', 'open'),
  ('inbound_line', '*', 'error'),
  ('inbound_line', 'open', 'partial'),
  ('inbound_line', 'open', 'complete'),
  ('inbound_line', 'partial', 'complete'),
  ('inbound_line', 'partial', 'open'),
  ('inbound_line', 'complete', 'partial'),
  ('inbound_line', 'complete', 'open'),
  ('inbound_line', 'error', 'open'),
  ('inbound_line', 'open', 'cancelled'),
  ('inbound_line', 'error', 'cancelled'),
  ('receipt_part', '*', 'open'),
  ('receipt_part', 'open', 'queued'),
  ('receipt_part', 'queued', 'confirmed'),
  ('receipt_part', 'queued', 'rejected'),
  ('receipt_part', 'rejected', 'queued'),
  ('receipt_part', 'rejected', 'confirmed'),
  ('wave', '*', 'open'),
  ('wave', 'open', 'released'),
  ('wave', 'released', 'open'),
  ('wave', 'released', 'picking'),
  ('wave', 'released', 'done'),
  ('wave', 'picking', 'done'),
  ('wave', 'open', 'cancelled'),
  ('wave', 'released', 'cancelled'),
  ('pick_run', '*', 'open'),
  ('pick_run', 'open', 'assigned'),
  ('pick_run', 'assigned', 'open'),
  ('pick_run', 'open', 'in_progress'),
  ('pick_run', 'assigned', 'in_progress'),
  ('pick_run', 'in_progress', 'open'),
  ('pick_run', 'in_progress', 'done'),
  ('pick_run', 'open', 'done'),
  ('pick_run', 'assigned', 'done'),
  ('pick_run', 'open', 'cancelled'),
  ('pick_run', 'assigned', 'cancelled'),
  ('pick_run', 'in_progress', 'cancelled'),
  ('count_doc', '*', 'planned'),
  ('count_doc', 'planned', 'counting'),
  ('count_doc', 'counting', 'closed'),
  ('count_doc', 'planned', 'cancelled'),
  ('count_doc', 'counting', 'cancelled'),
  ('count_location', '*', 'pending'),
  ('count_location', '*', 'counting'),
  ('count_location', 'pending', 'counting'),
  ('count_location', 'counting', 'done'),
  ('count_location', 'counting', 'incomplete'),
  ('count_location', 'pending', 'cancelled'),
  ('count_location', 'counting', 'cancelled'),
  ('replan_request', '*', 'open'),
  ('replan_request', 'open', 'done'),
  ('replan_request', 'open', 'cancelled'),
  ('parcel', '*', 'open'),
  ('parcel', 'open', 'closed'),
  ('parcel', 'closed', 'open'),
  ('parcel', 'cancelled', 'open'),
  ('parcel', 'closed', 'shipped'),
  ('parcel', 'open', 'cancelled'),
  ('parcel', 'closed', 'cancelled'),
  ('shipment', '*', 'open'),
  ('shipment', 'open', 'shipped'),
  ('shipment', 'open', 'cancelled'),
  ('task', '*', 'open'),
  ('task', 'open', 'assigned'),
  ('task', 'assigned', 'open'),
  ('task', 'assigned', 'in_progress'),
  ('task', 'open', 'in_progress'),
  ('task', 'in_progress', 'done'),
  ('task', 'open', 'cancelled'),
  ('task', 'assigned', 'cancelled'),
  ('task', 'in_progress', 'cancelled');

