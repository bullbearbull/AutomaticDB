-- 되돌리기 어려운 변경에 필요한 기기의 수를 관리자가 정한다. 처음 값은 1이다.

-- 가장 큰 수는 한 사람이 등록할 수 있는 기기의 수다.
ALTER TABLE access.login_policy ADD COLUMN devices_for_change integer NOT NULL DEFAULT 1
    CHECK (devices_for_change BETWEEN 1 AND 20);

-- 이미 쓰고 있으면 지금까지의 2를 그대로 둔다. 판을 올렸다고 보호가 말없이 낮아지지 않게 한다.
UPDATE access.login_policy SET devices_for_change = 2 WHERE EXISTS (SELECT 1 FROM access.account);
