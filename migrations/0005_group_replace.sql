-- 프로그램이 보낸 자료를 묶음마다 통째로 바꾼다. 지역과 달이 같은 거래처럼 행마다 키가 없는
-- 자료에 쓴다. 보낸 행에 나온 열쇠의 값마다, 표에서 그 값이 같은 행을 모두 새 행으로 바꾼다.

ALTER TABLE load.feed
    DROP CONSTRAINT feed_mode_check,
    ADD CONSTRAINT feed_mode_check CHECK (mode IN ('append', 'upsert', 'replace')),
    -- 묶음을 가르는 컬럼. 프로그램이 부르는 이름이고, 사람이 확정한다.
    ADD COLUMN group_by text[] NOT NULL DEFAULT '{}',
    -- 확정할 때 프로그램이 알린 방법과 열쇠. 사람이 고른 것과 다를 수 있다. 뒤에 달라지면 다시 묻는다.
    ADD COLUMN sent jsonb,
    ADD CONSTRAINT feed_group_by_check CHECK ((mode IS NOT DISTINCT FROM 'replace') = (group_by <> '{}'));
-- 통째로 바꾸는 표에는 자료를 하나만 넣는다. 다른 자료가 넣은 행까지 지우지 않게 한다.
CREATE UNIQUE INDEX ON load.feed (table_id) WHERE mode = 'replace';

-- 조각이 묶음을 가른 컬럼. 해시는 이것이 같은 조각끼리만 견준다. 묶음마다 바꾼 조각에만 적는다.
ALTER TABLE load.batch
    ADD COLUMN group_by bigint[] CHECK (group_by IS NULL OR mode = 'replace');
-- 묶음마다 바꿀 표에 다른 자료가 넣은 행이 남아 있는지 본다.
GRANT SELECT (table_id, feed_id, status) ON load.batch TO schema_writer;

-- 조각마다 바꾼 묶음. 늦게 온 앞의 것이 덮지 않게 하고, 되돌릴 차례를 안다.
CREATE TABLE load.batch_group (
    batch_id   bigint NOT NULL REFERENCES load.batch ON DELETE CASCADE,
    -- 열쇠의 값을 이어서 잰 해시. 값은 적지 않는다.
    group_hash bytea NOT NULL,
    -- 더 나중의 것이 있어 건드리지 않고 둔 묶음인가.
    kept       boolean NOT NULL DEFAULT false,
    PRIMARY KEY (batch_id, group_hash)
);
CREATE INDEX ON load.batch_group (group_hash);
GRANT SELECT, INSERT, UPDATE (kept), DELETE ON load.batch_group TO loader;

-- 표에 이미 있는 행과 모든 값이 같은 새 행을 짝지어 둔다. 짝이 있는 행은 건드리지 않는다.
ALTER TABLE load.staged_row ADD COLUMN same_as uuid;
CREATE INDEX ON load.staged_row (same_as) WHERE same_as IS NOT NULL;
