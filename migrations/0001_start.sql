-- 처음 쓰는 표와 DB 계정.
--
-- 업무 데이터는 business에, 표와 컬럼의 뜻은 catalog에 둔다. 두 곳 모두 정해 둔 DB 계정만 닿는다.

DROP SCHEMA public;

-- 웹이 쓰는 계정. 읽기만 한다.
CREATE ROLE internal_reader LOGIN;
ALTER ROLE internal_reader SET default_transaction_read_only = on;
ALTER ROLE internal_reader SET statement_timeout = '30s';
ALTER ROLE internal_reader SET idle_in_transaction_session_timeout = '30s';

-- 표를 만들고 바꾸는 계정. 웹은 쓰지 않는다.
CREATE ROLE schema_writer LOGIN;
ALTER ROLE schema_writer SET lock_timeout = '5s';

DO $$
BEGIN
    EXECUTE format(
        'GRANT CONNECT ON DATABASE %I TO internal_reader, schema_writer', current_database()
    );
END
$$;

CREATE SCHEMA business AUTHORIZATION schema_writer;
GRANT USAGE ON SCHEMA business TO internal_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE schema_writer IN SCHEMA business
    GRANT SELECT ON TABLES TO internal_reader;

GRANT USAGE ON SCHEMA catalog TO internal_reader, schema_writer;

CREATE TABLE catalog.table_entry (
    table_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL UNIQUE
                CHECK (name ~ '^[a-z][a-z0-9_]*$' AND octet_length(name) <= 63),
    label       text NOT NULL,
    row_meaning text NOT NULL,
    description text NOT NULL DEFAULT ''
);

CREATE TABLE catalog.column_entry (
    column_id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    table_id           bigint NOT NULL REFERENCES catalog.table_entry ON DELETE CASCADE,
    position           integer NOT NULL,
    name               text NOT NULL
                       CHECK (name ~ '^[a-z][a-z0-9_]*$' AND octet_length(name) <= 63),
    label              text NOT NULL,
    description        text NOT NULL DEFAULT '',
    unit               text,
    is_key             boolean NOT NULL DEFAULT false,
    sensitivity        text NOT NULL DEFAULT 'L0'
                       CHECK (sensitivity IN ('L0', 'L1', 'L2', 'L3')),
    -- 등급을 누가 정했는가. L0는 안전하다는 뜻이 아니라서 따로 적는다.
    sensitivity_status text NOT NULL DEFAULT 'unreviewed'
                       CHECK (sensitivity_status
                              IN ('unreviewed', 'not_found', 'detected', 'confirmed')),
    UNIQUE (table_id, name),
    UNIQUE (table_id, position)
);

COMMENT ON TABLE catalog.table_entry IS '업무 표의 이름과 뜻';
COMMENT ON TABLE catalog.column_entry IS '업무 표의 컬럼마다 이름, 뜻, 단위, 민감도';

GRANT SELECT ON catalog.table_entry, catalog.column_entry TO internal_reader;
GRANT SELECT, INSERT, UPDATE ON catalog.table_entry, catalog.column_entry TO schema_writer;
