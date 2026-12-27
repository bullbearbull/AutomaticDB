-- 묶음을 통째로 바꿀 때, 새로 낼 때마다 모든 행에서 달라지는 컬럼. 접수번호나 판의 번호가 그렇다.
-- 그것만 달라진 행까지 없어지는 행으로 세면 고칠 때마다 멈춘다. 프로그램이 부르는 이름이고, 사람이
-- 확정한다.
ALTER TABLE load.feed
    ADD COLUMN renewed text[] NOT NULL DEFAULT '{}',
    ADD CONSTRAINT feed_renewed_check CHECK (renewed = '{}' OR (mode IS NOT DISTINCT FROM 'replace'));
