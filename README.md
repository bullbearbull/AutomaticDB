# AutomaticDB

PostgreSQL 앞에 두는 데이터 미들웨어입니다. 사람도 프로그램도 DB에 직접 붙지 않고, 이 미들웨어를 거쳐 데이터를 넣고 조회합니다.

> **개발 초기입니다.** 지금은 설치해서 켜고, 함께 든 예시 자료를 API로 조회하는 데까지 됩니다. 아직 로그인이 없고 자료를 넣는 기능도 없습니다. 실제 자료에는 쓰지 마세요.

## 켜 보기

macOS(13 이상)와 리눅스에서 돕니다. 윈도우는 아직 지원하지 않습니다. [uv](https://docs.astral.sh/uv/)가 필요합니다.

```sh
git clone https://github.com/bullbearbull/AutomaticDB.git
cd AutomaticDB
uv run python tools/fetch_postgres.py   # macOS만. PostgreSQL 18을 내려받습니다(약 460MB)
uv run automaticdb start
```

리눅스에서는 내려받기 대신 [PostgreSQL이 내는 패키지](https://www.postgresql.org/download/linux/)로 `postgresql-18`을 설치합니다. PostgreSQL을 따로 켜거나 설정할 필요는 없습니다. AutomaticDB가 자기 데이터 폴더를 만들어 스스로 켜고 끕니다.

다른 터미널에서 예시 자료를 넣고 조회합니다.

```sh
uv run automaticdb sample
curl -s localhost:8710/v1/tables
curl -s localhost:8710/v1/query -H 'Content-Type: application/json' -d '{
  "table": "sample_purchase_order",
  "select": ["order_no", "ordered_on", "amount_krw"],
  "where": [{"column": "is_canceled", "op": "eq", "value": false}],
  "order_by": [{"column": "amount_krw", "dir": "desc"}],
  "limit": 5
}'
```

끄려면 켠 터미널에서 Ctrl+C를 누르거나 `uv run automaticdb stop`을 실행합니다.

## 명령

| 명령 | 하는 일 |
| --- | --- |
| `automaticdb start` | PostgreSQL과 웹을 켭니다. `--port`(기본값 8710), `--workers`(기본값 2) |
| `automaticdb stop` | 끕니다 |
| `automaticdb status` | 돌고 있는지와 주소를 보여 줍니다 |
| `automaticdb sample` | 지어낸 예시 자료를 넣습니다 |
| `automaticdb setup-accounts` | 전용 운영체제 계정을 만듭니다(리눅스, 관리자 권한) |

데이터는 macOS에서는 `~/Library/Application Support/AutomaticDB`, 리눅스에서는 `~/.local/share/automaticdb`에 둡니다. 다른 곳에 두려면 `setup-accounts`를 뺀 모든 명령에 `--home`을 적습니다.

### 전용 계정으로 켜기(리눅스)

관리자 권한으로 켜면 DB와 웹이 서로 다른 전용 운영체제 계정으로 돕니다. 여럿이 쓰는 서버에서는 이렇게 켭니다. 데이터는 `/var/lib/automaticdb`에 둡니다. 프로그램은 모든 계정이 읽을 수 있는 폴더(예: `/opt`)에 설치합니다.

```sh
sudo automaticdb setup-accounts
sudo automaticdb start
```

보통 사용자로 켜면 모두 그 사용자의 계정으로 돕니다. 이때는 같은 계정으로 켠 다른 프로그램도 데이터를 읽고 바꿀 수 있습니다.

## API

`http://localhost:8710`에서 받고, 이 PC에서만 열립니다. 요청의 모양은 `/v1/openapi.json`에 있습니다.

| 주소 | 답 |
| --- | --- |
| `GET /v1/health` | 버전과 상태 |
| `GET /v1/tables` | 표의 목록 |
| `GET /v1/tables/{name}` | 표와 컬럼의 이름, 뜻, 단위, 타입 |
| `POST /v1/query` | 조건에 맞는 행. SQL은 받지 않습니다 |

모든 답에는 `request_id`와 `ok`가 있습니다. `ok`가 `false`이면 `error`에 무엇이 어디에서 틀렸고 어떻게 고치면 되는지가 있습니다. 숫자와 날짜는 글자로 줍니다. 큰 수와 소수가 받는 쪽에서 깎이지 않게 하려는 것입니다.

## 만들려는 것

- 표 데이터를 받아, 사람이 확정한 스키마에 맞춰 저장합니다.
- 화면으로도 조회합니다.
- 로그인, 컬럼별 내보내기 설정, 접근 기록, 보존 기간 설정을 둡니다.
- 내 PC 한 대에서 혼자 쓰는 것을 기본으로 하고, 사내 서버에 설치해 여럿이 쓸 수도 있게 합니다.

## 개발

```sh
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest
```

시험은 진짜 PostgreSQL을 임시 폴더에 켜서 합니다. 전용 계정으로 켜는 방식은 리눅스에서 `setup-accounts`를 마친 뒤 관리자 권한으로 `AUTOMATICDB_TEST_DEDICATED=1`을 적고 돌립니다.

| 폴더 | 담은 것 |
| --- | --- |
| `src/automaticdb/` | 미들웨어 코드 |
| `migrations/` | 이 프로그램이 스스로 쓰는 표의 마이그레이션 |
| `tests/` | 자동 시험 |
| `tools/` | 개발할 때 쓰는 도구 |

## 라이선스

[Apache License 2.0](LICENSE). 내려받는 PostgreSQL에는 그쪽의 라이선스가 적용됩니다.
