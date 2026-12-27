-- 프로그램이 토큰으로 자료를 넣는 데에 쓰는 표.
--
-- 처음 온 자료와 모양이 바뀐 자료는 사람이 화면에서 확정한다. 확정한 것은 집행만 적는다.

-- 토큰은 조회만 하거나 넣기만 한다.
ALTER TABLE access.api_token
    DROP CONSTRAINT api_token_abilities_check,
    ADD CONSTRAINT api_token_abilities_check
        CHECK (abilities IN (ARRAY['data:read'], ARRAY['data:load'])),
    -- 넣는 토큰은 표를 하나하나 적는다.
    ADD CHECK (NOT all_tables OR abilities = ARRAY['data:read']);

-- 넣는 토큰이 부를 표의 이름. 아직 없는 표도 적을 수 있다. 어느 표에 들어가는지는 사람이 자료를
-- 확정할 때 정하므로, 뒤에 표의 이름을 바꿔도 프로그램은 이 이름을 그대로 쓴다.
CREATE TABLE access.api_token_target (
    token_id bigint NOT NULL REFERENCES access.api_token ON DELETE CASCADE,
    name     text NOT NULL,
    PRIMARY KEY (token_id, name)
);
GRANT SELECT ON access.api_token_target TO web_state;
GRANT SELECT, INSERT ON access.api_token_target TO access_writer;

-- 프로그램이 되풀이해 보내는 자료 하나.
CREATE TABLE load.feed (
    feed_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service      text NOT NULL,
    dataset      text NOT NULL,
    -- 프로그램이 부르는 표의 이름.
    target       text NOT NULL,
    -- 이 자료를 처음 보낸 토큰을 발급한 사람.
    account_id   bigint NOT NULL REFERENCES access.account,
    created_at   timestamptz NOT NULL DEFAULT now(),
    -- 사람이 확정하기를 기다리는 모양. 기다리는 것이 없으면 비어 있다.
    proposal     jsonb,
    proposed_at  timestamptz,
    -- 여기부터는 사람이 확정한 것이다. table_id가 비어 있으면 아직 확정하지 않았다.
    table_id     bigint REFERENCES catalog.table_entry ON DELETE SET NULL,
    mode         text CHECK (mode IN ('append', 'upsert')),
    -- 프로그램이 부르는 컬럼의 이름마다 넣을 컬럼의 번호. 넣지 않기로 했으면 null이다.
    columns      jsonb NOT NULL DEFAULT '{}',
    confirmed_by bigint REFERENCES access.account,
    confirmed_at timestamptz,
    UNIQUE (service, dataset, target)
);
CREATE INDEX ON load.feed (table_id);
GRANT SELECT, INSERT (service, dataset, target, account_id), UPDATE (proposal, proposed_at)
    ON load.feed TO loader;
GRANT SELECT, UPDATE ON load.feed TO schema_writer;

-- 자료의 조각 하나도 묶음 하나로 적는다. 사람이 올린 파일이면 아래의 칸이 비어 있다.
ALTER TABLE load.batch
    ALTER COLUMN plan DROP NOT NULL,
    ADD COLUMN feed_id      bigint REFERENCES load.feed,
    ADD COLUMN token_id     bigint REFERENCES access.api_token,
    ADD COLUMN service      text,
    -- 수집 하나의 번호와, 그 안에서 몇 번째 조각인가. 번호가 같은 조각은 한 번만 넣는다.
    ADD COLUMN run_id       text,
    ADD COLUMN piece_no     integer,
    -- 자료의 어느 부분인가. 조회 조건이 들어 있어 밖으로 가는 답에는 싣지 않는다.
    ADD COLUMN slice        text,
    ADD COLUMN collected_at timestamptz,
    -- 알림의 해시. 같은 번호로 다른 내용이 왔는지 본다.
    ADD COLUMN announced    bytea,
    -- 보내는 쪽의 기록이 어디까지 왔는가. 적어 두기만 한다.
    ADD COLUMN anchor       jsonb,
    -- 멈춘 조각을 그래도 넣기로 했으면, 그때 사람이 본 결과. 더 나빠졌으면 다시 묻는다.
    ADD COLUMN accepted     jsonb,
    ADD UNIQUE (service, run_id, piece_no),
    ADD CHECK (num_nulls(feed_id, service, run_id, piece_no, slice, collected_at, announced)
               IN (0, 7)),
    ADD CHECK (plan IS NOT NULL OR feed_id IS NOT NULL),
    DROP CONSTRAINT batch_status_check,
    -- waiting은 사람이 봐야 하고, refused는 사람이 받지 않기로 했다.
    ADD CONSTRAINT batch_status_check CHECK (status IN
        ('open', 'staged', 'loaded', 'rolled_back', 'waiting', 'refused'));

-- 조각은 번호로 거르므로, 내용이 같은 조각이 둘 있어도 된다.
DROP INDEX load.batch_table_id_source_sha256_idx;
CREATE UNIQUE INDEX ON load.batch (table_id, source_sha256)
    WHERE status = 'loaded' AND feed_id IS NULL;
-- 이 표에 더 나중의 것이 있는지 본다. 사람이 올린 파일은 넣은 때로 견준다.
CREATE INDEX ON load.batch (table_id, coalesce(collected_at, loaded_at)) WHERE status = 'loaded';
CREATE INDEX ON load.batch (feed_id) WHERE status = 'waiting';

-- 되돌린 수집. 아직 오지 않았던 조각이 뒤늦게 와도 넣지 않는다.
CREATE TABLE load.undone_run (
    service   text NOT NULL,
    run_id    text NOT NULL,
    undone_at timestamptz NOT NULL DEFAULT now(),
    undone_by bigint NOT NULL REFERENCES access.account,
    PRIMARY KEY (service, run_id)
);
GRANT SELECT, INSERT ON load.undone_run TO loader;

-- 값이 그대로여서 고치지 않은 행을, 어느 묶음이 마지막으로 보았는가. 행에 적힌 묶음보다 나중의 것만
-- 적는다. 앞서 수집한 것이 늦게 와도 덮지 않게 한다. 프로그램이 넣는 표의 행만 적는다.
CREATE TABLE load.row_seen (
    table_id bigint NOT NULL REFERENCES catalog.table_entry ON DELETE CASCADE,
    row_ref  uuid NOT NULL,
    -- 색인도 외래 키도 두지 않는다. 같은 행을 볼 때마다 이 칸만 바뀐다.
    batch_id bigint NOT NULL,
    PRIMARY KEY (table_id, row_ref)
) WITH (fillfactor = 70);
GRANT SELECT, INSERT, UPDATE (batch_id), DELETE ON load.row_seen TO loader;

-- 큰 조각을 나눠 보낼 때 받아 둔 덩어리. 넣고 나면 지운다. 보낸 토큰이 있어야 열 수 있게 잠가 둔다.
CREATE UNLOGGED TABLE load.part (
    batch_id bigint NOT NULL REFERENCES load.batch ON DELETE CASCADE,
    part_no  integer NOT NULL,
    token_id bigint NOT NULL REFERENCES access.api_token,
    gzipped  boolean NOT NULL,
    body     bytea NOT NULL,
    PRIMARY KEY (batch_id, part_no)
);
-- 잠근 것은 압축되지 않는다.
ALTER TABLE load.part ALTER COLUMN body SET STORAGE EXTERNAL;
GRANT SELECT, INSERT, UPDATE, DELETE ON load.part TO loader;
