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
-- 확정할 때, 사람이 화면에서 본 뒤에 설명이 바뀌었는지 본다. 설명의 내용은 읽지 않는다.
GRANT SELECT (service, dataset, target, told_at) ON load.description TO schema_writer;
