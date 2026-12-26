-- 프로그램이 토큰으로 자료를 넣는 데에 쓰는 표.
--
-- 처음 온 자료와 모양이 바뀐 자료는 사람이 화면에서 확정한다. 확정한 것은 집행만 적는다.

-- 토큰은 조회만 하거나 넣기만 한다. 넣는 토큰이 새어도 표의 값을 읽지 못한다.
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
    mode         text CHECK (mode IN ('append', 'upsert', 'replace')),
    -- 프로그램이 부르는 컬럼의 이름마다 넣을 컬럼의 번호. 넣지 않기로 했으면 null이다.
    columns      jsonb NOT NULL DEFAULT '{}',
    confirmed_by bigint REFERENCES access.account,
    confirmed_at timestamptz,
    UNIQUE (service, dataset, target)
);
CREATE INDEX ON load.feed (table_id);
GRANT SELECT, INSERT, UPDATE (proposal, proposed_at) ON load.feed TO loader;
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
    -- 멈춘 조각을 그래도 넣기로 했으면, 그때 사람이 본 결과.
    ADD COLUMN accepted     jsonb,
    ADD UNIQUE (service, run_id, piece_no),
    ADD CHECK (num_nulls(feed_id, service, run_id, piece_no, slice, collected_at, announced)
               IN (0, 7)),
    ADD CHECK (plan IS NOT NULL OR feed_id IS NOT NULL),
    DROP CONSTRAINT batch_status_check,
    -- waiting은 사람이 봐야 하고, refused는 사람이 받지 않기로 했고, outdated는 더 새것이 있었다.
    ADD CONSTRAINT batch_status_check CHECK (status IN
        ('open', 'staged', 'loaded', 'rolled_back', 'waiting', 'refused', 'outdated'));

-- 조각은 번호로 거르므로, 내용이 같은 조각이 둘 있어도 된다.
DROP INDEX load.batch_table_id_source_sha256_idx;
CREATE UNIQUE INDEX ON load.batch (table_id, source_sha256)
    WHERE status = 'loaded' AND feed_id IS NULL;
-- 같은 부분의 앞 조각을 찾는다.
CREATE INDEX ON load.batch (feed_id, slice, collected_at) WHERE status = 'loaded';
-- 이 표에 더 나중에 수집한 것이 있는지 본다.
CREATE INDEX ON load.batch (table_id, collected_at) WHERE status = 'loaded';
CREATE INDEX ON load.batch (feed_id) WHERE status = 'waiting';

-- 큰 조각을 나눠 보낼 때 받아 둔 덩어리. 넣고 나면 지운다. 받은 그대로 둔다.
CREATE UNLOGGED TABLE load.part (
    batch_id bigint NOT NULL REFERENCES load.batch ON DELETE CASCADE,
    part_no  integer NOT NULL,
    sha256   bytea NOT NULL,
    gzipped  boolean NOT NULL,
    body     bytea NOT NULL,
    PRIMARY KEY (batch_id, part_no)
);
-- 압축해서 오는 것이 보통이라 다시 압축하지 않는다.
ALTER TABLE load.part ALTER COLUMN body SET STORAGE EXTERNAL;
GRANT SELECT, INSERT, UPDATE, DELETE ON load.part TO loader;

-- 키가 없는 표에서 앞 조각의 행과 똑같은 새 행을 짝지어 둔다. 짝이 있는 행은 건드리지 않는다.
ALTER TABLE load.staged_row ADD COLUMN same_as uuid;
