-- Pipeline B history database, schema version 1.
--
-- Permanent, unlike manifest.sqlite: nothing here is re-derivable short of a
-- full re-backfill against a source that stalls for a minute on roughly half
-- its responses. Later versions are reached by forward migrations in store.py,
-- never by rebuilding.

-- One row per publication the listing showed us, fetched or not.
CREATE TABLE filings (
    document_id            INTEGER NOT NULL,
    version                INTEGER NOT NULL,
    kind                   TEXT    NOT NULL,  -- distribution | monthly | quarterly | annual
    fundosnet_id           INTEGER NOT NULL,
    entity_cnpj            TEXT    NOT NULL,  -- 14 digits
    fund_description       TEXT    NOT NULL DEFAULT '',
    category               TEXT    NOT NULL DEFAULT '',
    doc_type               TEXT    NOT NULL DEFAULT '',
    reference_date         TEXT,              -- yyyy-mm or yyyy-mm-dd, as clock.parse_reference
    reference_date_format  TEXT,
    delivery_at            TEXT    NOT NULL,  -- ISO, source timezone
    delivery_date          TEXT    NOT NULL,  -- yyyy-mm-dd
    -- What the listing last said: active | inactive | cancelled. Refreshed by
    -- every listing that sees the row, revalidation included.
    source_state           TEXT    NOT NULL DEFAULT 'active',
    source_status_text     TEXT    NOT NULL DEFAULT '',
    superseded_by_id       INTEGER,
    superseded_by_version  INTEGER,
    -- NULL until fetched. Kept forever, so the curated tables can always be
    -- rebuilt from what the source actually sent.
    raw_xml                BLOB,
    content_sha256         TEXT,               -- integrity only, never identity
    fetched_at             TEXT,
    fetch_attempts         INTEGER NOT NULL DEFAULT 0,
    last_error             TEXT,
    parsed_version         INTEGER,            -- PARSER_VERSION that produced facts/curated rows
    seen_at                TEXT    NOT NULL,
    card_path              TEXT,               -- relative to documents_root, once rendered
    PRIMARY KEY (document_id, version)
);

CREATE INDEX filings_entity_kind ON filings (fundosnet_id, kind, reference_date);
CREATE INDEX filings_delivery ON filings (delivery_date);

-- Every leaf and every attribute of a fetched filing, in document order.
-- `path` is slash-joined element names from below the root; an attribute is
-- `path@name`. `ordinal` numbers repeated occurrences of one path.
CREATE TABLE facts (
    document_id  INTEGER NOT NULL,
    version      INTEGER NOT NULL,
    path         TEXT    NOT NULL,
    ordinal      INTEGER NOT NULL,
    value_text   TEXT,
    value_num    REAL,
    PRIMARY KEY (document_id, version, path, ordinal),
    FOREIGN KEY (document_id, version) REFERENCES filings (document_id, version) ON DELETE CASCADE
);

-- Per-entity sync progress. `oldest_date` is how far back the history has
-- been backfilled; widening the configured depth past it triggers more.
CREATE TABLE sync_state (
    fundosnet_id         INTEGER PRIMARY KEY,
    oldest_date          TEXT,
    last_delivery_date   TEXT,
    last_synced_at       TEXT
);

CREATE TABLE meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Curated tables. They hold rows for *live* filings only (active at the
-- source, not superseded, fetched and parsed), and are rebuilt from `filings`
-- whenever the parser changes.

CREATE TABLE distributions (
    document_id        INTEGER NOT NULL,
    version            INTEGER NOT NULL,
    ordinal            INTEGER NOT NULL,
    fundosnet_id       INTEGER NOT NULL,
    kind               TEXT    NOT NULL,   -- Rendimento | Amortizacao | other element name
    isin               TEXT,
    ticker             TEXT,
    base_date          TEXT,
    payment_date       TEXT,
    amount             REAL,               -- per unit, BRL
    reference_period   TEXT,
    tax_exempt         INTEGER,            -- 1 / 0 / NULL
    approval_act       TEXT,
    amortization_type  TEXT,               -- Amortizacao@tipo: Parcial | Total | NULL
    PRIMARY KEY (document_id, version, ordinal)
);

CREATE TABLE monthly (
    document_id              INTEGER NOT NULL,
    version                  INTEGER NOT NULL,
    fundosnet_id             INTEGER NOT NULL,
    competence               TEXT,         -- yyyy-mm
    total_assets             REAL,
    net_equity               REAL,
    units                    REAL,
    nav_per_unit             REAL,
    admin_fee_pct            REAL,
    custodian_fee_pct        REAL,
    effective_return_pct     REAL,
    patrimonial_return_pct   REAL,
    dividend_yield_pct       REAL,
    amortization_pct         REAL,
    holders_total            INTEGER,
    holders_date             TEXT,
    holders_individuals      INTEGER,
    liquidity                REAL,         -- cash + public/private bonds + fixed-income funds
    real_estate              REAL,         -- sum of DireitosBensImoveis
    real_estate_securities   REAL,         -- CRI/CRA + LCI/LCA + LH + LIG
    fii_shares               REAL,
    receivables_rent         REAL,
    income_to_distribute     REAL,
    total_liabilities        REAL,
    PRIMARY KEY (document_id, version)
);

CREATE TABLE quarterly_properties (
    document_id        INTEGER NOT NULL,
    version            INTEGER NOT NULL,
    ordinal            INTEGER NOT NULL,
    fundosnet_id       INTEGER NOT NULL,
    reference_date     TEXT,
    category           TEXT    NOT NULL,   -- ImoveisRendaAcabados, ...
    name               TEXT,
    address            TEXT,
    area               REAL,
    units              REAL,
    vacancy_pct        REAL,
    delinquency_pct    REAL,
    revenue_share_pct  REAL,
    PRIMARY KEY (document_id, version, ordinal)
);

CREATE TABLE quarterly_result (
    document_id                   INTEGER NOT NULL,
    version                       INTEGER NOT NULL,
    fundosnet_id                  INTEGER NOT NULL,
    reference_date                TEXT,
    rental_income                 REAL,   -- financial basis
    real_estate_result            REAL,
    securities_result             REAL,
    liquidity_result              REAL,
    expenses_total                REAL,
    admin_fee                     REAL,
    quarter_result_accounting     REAL,
    quarter_result_financial      REAL,
    accumulated_financial_result  REAL,
    distributable_minimum         REAL,
    declared_income               REAL,
    income_paid_in_advance        REAL,
    income_payable                REAL,
    retained_income               REAL,
    PRIMARY KEY (document_id, version)
);

CREATE TABLE quarterly_receivables (
    document_id      INTEGER NOT NULL,
    version          INTEGER NOT NULL,
    ordinal          INTEGER NOT NULL,
    fundosnet_id     INTEGER NOT NULL,
    reference_date   TEXT,
    asset_class      TEXT    NOT NULL,   -- CriCra, LciLca, FII, ...
    issuer           TEXT,
    issuer_cnpj      TEXT,
    issue            TEXT,
    series           TEXT,
    quantity         REAL,
    value            REAL,
    PRIMARY KEY (document_id, version, ordinal)
);

CREATE TABLE annual (
    document_id                INTEGER NOT NULL,
    version                    INTEGER NOT NULL,
    fundosnet_id               INTEGER NOT NULL,
    reference_date             TEXT,
    manager                    TEXT,
    custodian                  TEXT,
    auditor                    TEXT,
    admin_fee_paid             REAL,
    admin_fee_pct_equity       REAL,
    admin_fee_pct_market       REAL,
    holders_up_to_5pct         INTEGER,
    holders_above_5pct         INTEGER,
    individuals_share_pct      REAL,
    assets_book_value          REAL,
    result_analysis            TEXT,
    economic_outlook           TEXT,
    next_period_outlook        TEXT,
    PRIMARY KEY (document_id, version)
);
