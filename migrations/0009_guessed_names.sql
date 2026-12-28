-- 이 컴퓨터의 AI가 지은 이름. 사람이 새 데이터를 추가할 때 먼저 채워 둘 값일 뿐이고, 확정하기 전에는
-- 표도 컬럼도 만들지 않는다.
CREATE TABLE load.guess (
    feed_id    bigint PRIMARY KEY REFERENCES load.feed ON DELETE CASCADE,
    -- 표의 이름, 한 행의 뜻, 컬럼마다의 이름과 개인정보인지. 컬럼이 많으면 여러 번에 나누어 채운다.
    names      jsonb NOT NULL DEFAULT '{"columns": {}}',
    -- 잇따라 답을 받지 못한 수와, 다시 물을 때. 받으면 0으로 돌린다.
    tries      integer NOT NULL DEFAULT 0,
    not_before timestamptz NOT NULL DEFAULT now(),
    -- 그날 물은 컬럼의 수. 보내는 쪽이 AI를 끝없이 돌리지 못하게 센다.
    asked      integer NOT NULL DEFAULT 0,
    asked_on   date NOT NULL DEFAULT current_date
);
GRANT SELECT, INSERT, UPDATE ON load.guess TO loader;
