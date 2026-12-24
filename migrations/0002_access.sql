-- 사람, 기기, 로그인, 토큰.
--
-- 웹은 로그인 상태와 일감만 적는다. 사람, 기기, 권한, 토큰을 만들고 바꾸는 일은 집행이 한다.

-- 웹이 로그인을 다루는 계정.
CREATE ROLE web_state LOGIN;
ALTER ROLE web_state SET statement_timeout = '10s';
ALTER ROLE web_state SET idle_in_transaction_session_timeout = '30s';

-- 집행이 사람과 토큰을 바꾸는 계정. 웹은 쓰지 않는다.
CREATE ROLE access_writer LOGIN;
ALTER ROLE access_writer SET statement_timeout = '10s';

DO $$
BEGIN
    EXECUTE format(
        'GRANT CONNECT ON DATABASE %I TO web_state, access_writer', current_database()
    );
END
$$;

CREATE SCHEMA access;
GRANT USAGE ON SCHEMA access TO web_state, access_writer;
-- 토큰의 범위를 표의 이름으로 찾는다.
GRANT USAGE ON SCHEMA catalog TO web_state, access_writer;
GRANT SELECT (table_id, name) ON catalog.table_entry TO web_state, access_writer;

CREATE TABLE access.account (
    account_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- 기기에 넘기는 번호. 뜻이 없는 난수다.
    handle     bytea NOT NULL UNIQUE CHECK (octet_length(handle) = 32),
    name       text NOT NULL,
    role       text NOT NULL CHECK (role IN ('admin', 'editor', 'viewer')),
    active     boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE access.device (
    device_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id    bigint NOT NULL REFERENCES access.account,
    credential_id bytea NOT NULL UNIQUE,
    public_key    bytea NOT NULL,
    -- 등록이 묶인 이름. 접속 주소의 이름이 다르면 쓸 수 없다.
    rp_id         text NOT NULL,
    transports    text[] NOT NULL,
    label         text NOT NULL,
    -- 여러 기기로 동기화되는 종류인가.
    synced        boolean NOT NULL,
    sign_count    bigint NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    last_used_at  timestamptz
);
CREATE INDEX ON access.device (account_id);

-- 한 줄만 있다.
CREATE TABLE access.login_policy (
    only_one       boolean PRIMARY KEY DEFAULT true CHECK (only_one),
    synced_devices text NOT NULL DEFAULT 'allowed'
                   CHECK (synced_devices IN ('allowed', 'restricted')),
    changed_at     timestamptz NOT NULL DEFAULT now()
);
INSERT INTO access.login_policy DEFAULT VALUES;

-- 지금 쓸 수 있는 기기. 동기화되는 종류를 막으면, 이미 등록한 것은 막은 때부터 14일 동안만 쓴다.
CREATE VIEW access.usable_device AS
SELECT d.*,
       CASE WHEN d.synced AND p.synced_devices = 'restricted'
            THEN p.changed_at + interval '14 days'
       END AS usable_until
FROM access.device d CROSS JOIN access.login_policy p
WHERE NOT d.synced
   OR p.synced_devices = 'allowed'
   OR p.changed_at + interval '14 days' > now();

-- 로그인 상태. 번호는 해시만 둔다. 기기를 지우면 그 기기로 켠 로그인도 끊긴다.
CREATE TABLE access.session (
    session_hash bytea PRIMARY KEY,
    page_hash    bytea NOT NULL,
    account_id   bigint NOT NULL REFERENCES access.account ON DELETE CASCADE,
    device_id    bigint NOT NULL REFERENCES access.device ON DELETE CASCADE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON access.session (device_id);

CREATE TABLE access.login_challenge (
    login_id   uuid PRIMARY KEY,
    challenge  bytea NOT NULL,
    expires_at timestamptz NOT NULL
);

CREATE TABLE access.login_failure (
    account_id bigint NOT NULL REFERENCES access.account ON DELETE CASCADE,
    address    text NOT NULL,
    failures   integer NOT NULL,
    last_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, address)
);

-- 서버 PC에서 낸 설정 코드. 해시만 둔다. 되살리는 코드이면 누구의 것인지도 적는다.
CREATE TABLE access.invitation (
    code_hash     bytea PRIMARY KEY,
    recovers      bigint REFERENCES access.account ON DELETE CASCADE,
    -- 동기화되는 패스키를 막아 두었어도 이 코드로는 받는가.
    allows_synced boolean NOT NULL,
    expires_at    timestamptz NOT NULL
);

-- 등록하는 중인 기기. 코드로 시작했거나, 이미 등록한 기기로 확인하고 시작했다.
CREATE TABLE access.registration (
    registration_id uuid PRIMARY KEY,
    code_hash       bytea REFERENCES access.invitation ON DELETE CASCADE,
    account_id      bigint REFERENCES access.account ON DELETE CASCADE,
    handle          bytea NOT NULL,
    name            text NOT NULL,
    -- 새 기기의 이름.
    label           text NOT NULL,
    challenge       bytea NOT NULL,
    expires_at      timestamptz NOT NULL,
    CHECK (code_hash IS NOT NULL OR account_id IS NOT NULL)
);

-- 기기로 다시 확인하기를 기다리는 변경. 확인은 여기 적힌 내용에만 묶인다.
CREATE TABLE access.confirmation (
    confirmation_id uuid PRIMARY KEY,
    account_id      bigint NOT NULL REFERENCES access.account ON DELETE CASCADE,
    change          jsonb NOT NULL,
    challenge       bytea NOT NULL,
    expires_at      timestamptz NOT NULL
);

CREATE TABLE access.api_token (
    token_id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- 토큰은 발급할 때 한 번만 보여 주고 해시만 둔다.
    token_hash       bytea NOT NULL UNIQUE,
    account_id       bigint NOT NULL REFERENCES access.account,
    label            text NOT NULL,
    abilities        text[] NOT NULL
                     CHECK (cardinality(abilities) > 0 AND abilities <@ ARRAY['data:read']),
    all_tables       boolean NOT NULL,
    destination      text NOT NULL DEFAULT 'external' CHECK (destination = 'external'),
    max_rows         integer NOT NULL CHECK (max_rows BETWEEN 1 AND 1000),
    calls_per_minute integer NOT NULL CHECK (calls_per_minute > 0),
    calls_per_day    integer NOT NULL CHECK (calls_per_day > 0),
    created_at       timestamptz NOT NULL DEFAULT now(),
    expires_at       timestamptz NOT NULL,
    stopped_at       timestamptz
);
CREATE INDEX ON access.api_token (account_id);

CREATE TABLE access.api_token_table (
    token_id bigint NOT NULL REFERENCES access.api_token ON DELETE CASCADE,
    table_id bigint NOT NULL REFERENCES catalog.table_entry ON DELETE CASCADE,
    PRIMARY KEY (token_id, table_id)
);
CREATE INDEX ON access.api_token_table (table_id);

CREATE TABLE access.token_use (
    token_id     bigint PRIMARY KEY REFERENCES access.api_token ON DELETE CASCADE,
    last_used_at timestamptz NOT NULL,
    minute       timestamptz NOT NULL,
    minute_calls integer NOT NULL,
    day          date NOT NULL,
    day_calls    integer NOT NULL
);

-- 권한을 주고 바꾸고 뺀 기록. 더하기만 한다. account_id가 비면 서버 PC의 명령이 한 일이다.
CREATE TABLE access.grant_history (
    history_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at         timestamptz NOT NULL DEFAULT now(),
    account_id bigint REFERENCES access.account,
    what       text NOT NULL,
    detail     jsonb NOT NULL
);

-- 웹이 집행에 맡기는 일감.
CREATE TABLE access.job (
    job_id      uuid PRIMARY KEY,
    kind        text NOT NULL,
    body        jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    result      jsonb
);
CREATE INDEX ON access.job (created_at) WHERE finished_at IS NULL;

-- 토큰을 멈추기만 한다. 만들거나 다시 켤 수는 없다.
CREATE FUNCTION access.stop_tokens(which bigint[], by_account bigint) RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    WITH stopped AS (
        UPDATE access.api_token SET stopped_at = now()
        WHERE token_id = ANY (which) AND stopped_at IS NULL
        RETURNING token_id
    ), noted AS (
        INSERT INTO access.grant_history (account_id, what, detail)
        SELECT by_account, 'token.stop', jsonb_build_object('token_id', token_id) FROM stopped
    )
    SELECT count(*)::integer FROM stopped
$$;
REVOKE ALL ON FUNCTION access.stop_tokens FROM PUBLIC;
GRANT EXECUTE ON FUNCTION access.stop_tokens TO web_state, access_writer;

GRANT SELECT ON access.account, access.device, access.usable_device, access.login_policy,
    access.api_token, access.api_token_table TO web_state;
GRANT UPDATE (sign_count, last_used_at) ON access.device TO web_state;
GRANT SELECT, INSERT, UPDATE, DELETE ON access.session, access.login_challenge,
    access.login_failure, access.token_use TO web_state;
GRANT SELECT, INSERT (job_id, kind, body) ON access.job TO web_state;

GRANT SELECT, INSERT, DELETE ON access.device, access.invitation, access.registration,
    access.confirmation TO access_writer;
GRANT UPDATE (sign_count, last_used_at) ON access.device TO access_writer;
GRANT SELECT, INSERT ON access.account, access.api_token, access.api_token_table
    TO access_writer;
GRANT SELECT ON access.usable_device TO access_writer;
GRANT SELECT, UPDATE ON access.login_policy TO access_writer;
GRANT INSERT ON access.grant_history TO access_writer;
GRANT SELECT, DELETE ON access.job, access.session, access.login_challenge,
    access.login_failure TO access_writer;
GRANT UPDATE (finished_at, result) ON access.job TO access_writer;
