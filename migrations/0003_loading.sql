-- 표 데이터를 받아 넣는 데에 쓰는 표와 DB 계정.
--
-- 웹은 받은 행을 대기 표에 두고 검사한 다음 업무 표에 넣는다. 업무 표를 만들고 바꾸는 일은
-- 사람이 확정한 뒤에 집행이 한다.

-- 웹이 받은 행을 넣고 되돌리는 계정. 표의 모양은 바꾸지 못한다.
CREATE ROLE loader LOGIN;
ALTER ROLE loader SET statement_timeout = '10min';
ALTER ROLE loader SET lock_timeout = '5s';
-- 큰 파일의 키를 견줄 때 디스크를 덜 쓴다. 함께 넣는 수는 웹이 적게 묶어 둔다.
ALTER ROLE loader SET work_mem = '32MB';
ALTER ROLE loader SET idle_in_transaction_session_timeout = '60s';

DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO loader', current_database());
END
$$;

GRANT USAGE ON SCHEMA business, catalog, access TO loader;
-- 대장에 넣은 사람의 이름을 보여 준다.
GRANT SELECT (account_id, name) ON access.account TO loader;
GRANT SELECT ON catalog.table_entry, catalog.column_entry TO loader;
-- MAINTAIN은 넣은 뒤에 줄 수를 다시 어림하는 데(ANALYZE) 쓴다.
GRANT SELECT, INSERT, UPDATE, DELETE, MAINTAIN ON ALL TABLES IN SCHEMA business TO loader;
ALTER DEFAULT PRIVILEGES FOR ROLE schema_writer IN SCHEMA business
    GRANT SELECT, INSERT, UPDATE, DELETE, MAINTAIN ON TABLES TO loader;

-- 한 번호가 한 사람을 가리키는 범위. 사번과 고객 번호는 값이 같아도 다른 사람이다.
CREATE TABLE catalog.number_system (
    -- 난수로 만든다. 차례로 붙이면 백업을 되살린 뒤 다른 체계가 같은 이름표를 받을 수 있다.
    system_id  text PRIMARY KEY CHECK (system_id ~ '^sk_[0-9a-f]{32}$'),
    label      text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE catalog.table_entry
    -- 누구의 정보인가. 비어 있으면 아직 묻지 않았다.
    -- column은 가리키는 컬럼이 있고, no_column은 사람의 정보는 있지만 가리키는 컬럼이 없다.
    ADD COLUMN subject   text CHECK (subject IN ('column', 'nobody', 'no_column')),
    ADD COLUMN hidden_at timestamptz;

ALTER TABLE catalog.column_entry
    -- 받을 때 값을 무엇으로 바꾸는가. 비어 있으면 그대로 두되, 신분 번호의 모양이 보이면 묻는다.
    ADD COLUMN replacement   text CHECK (replacement IN (
        'resident', 'foreigner', 'identity', 'passport', 'license', 'card', 'account', 'other',
        'inside', 'keep')),
    -- 이 컬럼이 누구의 정보인지를 가리키면, 그 번호의 체계.
    ADD COLUMN number_system text REFERENCES catalog.number_system,
    ADD COLUMN hidden_at     timestamptz;
CREATE UNIQUE INDEX ON catalog.column_entry (table_id) WHERE number_system IS NOT NULL;

-- 컬럼이 다른 표의 기본 키를 가리킨다.
CREATE TABLE catalog.relation (
    from_column bigint PRIMARY KEY REFERENCES catalog.column_entry ON DELETE CASCADE,
    to_column   bigint NOT NULL REFERENCES catalog.column_entry ON DELETE CASCADE,
    CHECK (from_column <> to_column)
);
CREATE INDEX ON catalog.relation (to_column);

-- 업무 표를 만들고 바꾼 기록. 더하기만 한다. 표를 지워도 남도록 이름으로 적는다.
CREATE TABLE catalog.change_history (
    change_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at         timestamptz NOT NULL DEFAULT now(),
    account_id bigint NOT NULL REFERENCES access.account,
    table_name text NOT NULL,
    what       text NOT NULL,
    detail     jsonb NOT NULL
);
CREATE INDEX ON catalog.change_history (table_name);

GRANT SELECT ON catalog.number_system, catalog.relation TO internal_reader, loader;
GRANT SELECT ON catalog.change_history TO loader;
GRANT SELECT, INSERT ON catalog.number_system TO schema_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON catalog.relation TO schema_writer;
GRANT SELECT, INSERT ON catalog.change_history TO schema_writer;
GRANT DELETE ON catalog.table_entry, catalog.column_entry TO schema_writer;

CREATE SCHEMA load;
GRANT USAGE ON SCHEMA load TO loader, schema_writer, access_writer;

CREATE SEQUENCE load.load_order;
GRANT USAGE ON SEQUENCE load.load_order TO loader;

-- 받은 것 하나. 되돌린 뒤에도 지우지 않는다.
CREATE TABLE load.batch (
    batch_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id     bigint NOT NULL REFERENCES access.account,
    -- 새 표이면 만든 뒤에 채운다.
    table_id       bigint REFERENCES catalog.table_entry ON DELETE SET NULL,
    table_name     text NOT NULL,
    source_name    text NOT NULL,
    source_sha256  bytea NOT NULL CHECK (octet_length(source_sha256) = 32),
    mode           text NOT NULL CHECK (mode IN ('append', 'upsert', 'replace')),
    -- 사람이 확정한 것. 파일을 어떻게 읽고 어느 열을 어디에 넣는가.
    plan           jsonb NOT NULL,
    -- 검사할 때의 컬럼들. 넣을 때 다르면 다시 검사한다.
    checked_as     jsonb,
    -- 넣은 파일의 열마다 [제목, 그 제목의 몇 번째, 모두 몇 개, 컬럼의 번호]. 넣지 않은 열은 번호가
    -- 비어 있다. 다음 파일의 열을 이것으로 맞춘다.
    titles         jsonb NOT NULL DEFAULT '[]',
    -- open은 알리기만 했고, staged는 행을 받아 검사했다.
    status         text NOT NULL DEFAULT 'open'
                   CHECK (status IN ('open', 'staged', 'loaded', 'rolled_back')),
    -- 줄 수와 틀린 행의 수.
    report         jsonb NOT NULL DEFAULT '{}',
    created_at     timestamptz NOT NULL DEFAULT now(),
    loaded_at      timestamptz,
    -- 넣은 차례. 먼저 받은 것을 나중에 넣을 수 있어 batch_id로는 알 수 없다.
    load_order     bigint UNIQUE,
    rolled_back_at timestamptz,
    rolled_back_by bigint REFERENCES access.account
);
-- 같은 표에 같은 파일은 한 번만 들어 있다.
CREATE UNIQUE INDEX ON load.batch (table_id, source_sha256) WHERE status = 'loaded';

-- 받는 중인 행. 넣고 나면 지운다. 서버가 갑자기 꺼지면 비는데, 그때는 다시 받는다.
CREATE UNLOGGED TABLE load.staged_row (
    batch_id     bigint NOT NULL REFERENCES load.batch ON DELETE CASCADE,
    -- 파일에서 이 행이 시작한 줄.
    line         bigint NOT NULL,
    -- 업무 표에 넣을 컬럼의 차례대로. 틀린 행이면 비어 있다.
    cells        text[],
    -- 가린 칸의 원래 값을 잠근 것. cells와 자리가 같다.
    sealed       bytea[],
    error        text,
    error_column text,
    PRIMARY KEY (batch_id, line)
);

-- 넣지 않은 행. 값은 두지 않는다. 고칠 수 있는 원본은 사람에게 있다.
CREATE TABLE load.rejected_row (
    batch_id    bigint NOT NULL REFERENCES load.batch ON DELETE CASCADE,
    line        bigint NOT NULL,
    error       text NOT NULL,
    column_name text,
    PRIMARY KEY (batch_id, line)
);

-- 바뀌거나 지워진 행의 앞 값. 더한 행은 적지 않는다.
CREATE TABLE load.row_history (
    batch_id bigint NOT NULL REFERENCES load.batch,
    table_id bigint NOT NULL REFERENCES catalog.table_entry ON DELETE CASCADE,
    row_ref  uuid NOT NULL,
    before   jsonb NOT NULL,
    PRIMARY KEY (batch_id, row_ref)
);
-- 되돌릴 때, 이 묶음이 넣은 행을 뒤의 묶음이 또 바꿨는지 찾는다.
CREATE INDEX ON load.row_history (table_id, ((before ->> '_batch_id')::bigint));

-- 가린 번호의 원래 값을 잠그는 열쇠의 공개된 쪽. 여는 쪽은 DB에 두지 않는다.
CREATE TABLE load.number_key (
    key_id     text PRIMARY KEY CHECK (key_id ~ '^[0-9a-f]{16}$'),
    public_key bytea NOT NULL CHECK (octet_length(public_key) = 32),
    created_at timestamptz NOT NULL DEFAULT now(),
    -- 여는 쪽이 이 PC에 있는가. 집행이 켜질 때마다 확인한다.
    available  boolean NOT NULL,
    -- 사람이 여는 쪽을 따로 옮겨 적으려고 본 때.
    shown_at   timestamptz
);

-- 묶음마다 다른 열쇠로 잠그고, 그 열쇠를 위의 열쇠로 잠가 둔다.
CREATE TABLE load.batch_key (
    batch_id bigint PRIMARY KEY REFERENCES load.batch ON DELETE CASCADE,
    key_id   text NOT NULL REFERENCES load.number_key,
    wrapped  bytea NOT NULL
);

-- 업무 표에는 가린 값만 두고, 원래 값은 잠가서 여기에 둔다. 가장 나중에 넣은 묶음이 지금 값이다.
CREATE TABLE load.sealed_value (
    column_id bigint NOT NULL REFERENCES catalog.column_entry ON DELETE CASCADE,
    row_ref   uuid NOT NULL,
    batch_id  bigint NOT NULL REFERENCES load.batch,
    -- 비어 있으면 이 묶음에서 번호가 없어졌다.
    sealed    bytea,
    PRIMARY KEY (column_id, row_ref, batch_id)
);
CREATE INDEX ON load.sealed_value (batch_id);
CREATE INDEX ON load.sealed_value (row_ref);

GRANT SELECT, INSERT, UPDATE ON load.batch TO loader;
GRANT SELECT, INSERT, UPDATE, DELETE, MAINTAIN ON load.staged_row TO loader;
GRANT SELECT, INSERT, DELETE ON load.rejected_row TO loader;
GRANT SELECT, INSERT, DELETE ON load.row_history TO loader;
GRANT SELECT ON load.number_key TO loader;
-- 웹은 잠근 값을 적고 지울 뿐, 다시 읽지 못한다.
GRANT SELECT (batch_id), INSERT, DELETE ON load.batch_key TO loader;
GRANT SELECT (column_id, row_ref, batch_id), INSERT, DELETE ON load.sealed_value TO loader;

-- 컬럼의 이름을 바꾸거나 지울 때 이력의 앞 값도 함께 고친다. 원래 값은 기기로 확인하고 연다.
GRANT SELECT, UPDATE (before) ON load.row_history TO schema_writer;
GRANT SELECT ON load.batch_key, load.sealed_value TO schema_writer;
GRANT SELECT (batch_id, load_order) ON load.batch TO schema_writer;
-- 받다가 만 것을 치우고, 열쇠가 있는지 적는다.
GRANT SELECT (batch_id, status, created_at), DELETE ON load.batch TO access_writer;
GRANT SELECT, INSERT, UPDATE (available, shown_at) ON load.number_key TO access_writer;
