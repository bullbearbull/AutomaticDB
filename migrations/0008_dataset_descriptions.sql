-- 프로그램이 데이터의 이름과 뜻을 행보다 먼저 보내 둔다. 사람이 새 데이터를 추가할 때 먼저 채워 둘
-- 값일 뿐이고, 확정하기 전에는 표도 컬럼도 만들지 않는다. 확정한 뒤에 바뀌어도 표는 그대로다.
CREATE TABLE load.description (
    service  text NOT NULL,
    dataset  text NOT NULL,
    -- 프로그램이 부르는 표의 이름.
    target   text NOT NULL,
    told     jsonb NOT NULL,
    -- 마지막으로 바꾼 토큰.
    token_id bigint NOT NULL REFERENCES access.api_token,
    told_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (service, dataset, target)
);
GRANT SELECT, INSERT, UPDATE (told, token_id, told_at), DELETE ON load.description TO loader;

-- 사람에게 물은 때. 설명이 바뀌면 채워 둔 값도 바뀌므로, 그때 다시 물은 것으로 본다.
CREATE VIEW load.asked AS
SELECT feed_id, greatest(f.proposed_at, d.told_at) AS asked_at
FROM load.feed f LEFT JOIN load.description d USING (service, dataset, target)
WHERE f.proposal IS NOT NULL;
GRANT SELECT ON load.asked TO loader, schema_writer;
