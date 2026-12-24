# AutomaticDB

PostgreSQL 앞에 두는 데이터 미들웨어입니다. 사람도 프로그램도 DB에 직접 붙지 않고, 이 미들웨어를 거쳐 데이터를 넣고 조회합니다.

> **개발 초기입니다.** 지금은 설치해서 켜고, 로그인해서 함께 든 예시 자료를 보는 데까지 됩니다. 아직 자료를 넣는 기능이 없습니다. 실제 자료에는 쓰지 마세요.

## 켜 보기

macOS(13 이상)와 리눅스에서 돕니다. 윈도우는 아직 지원하지 않습니다. [uv](https://docs.astral.sh/uv/)가 필요합니다.

```sh
git clone https://github.com/bullbearbull/AutomaticDB.git
cd AutomaticDB
uv run python tools/fetch_postgres.py   # macOS만. PostgreSQL 18을 내려받습니다(약 460MB)
uv run automaticdb start
```

리눅스에서는 내려받기 대신 [PostgreSQL이 내는 패키지](https://www.postgresql.org/download/linux/)로 `postgresql-18`을 설치합니다. PostgreSQL을 따로 켜거나 설정할 필요는 없습니다. AutomaticDB가 자기 데이터 폴더를 만들어 스스로 켜고 끕니다.

다른 터미널에서 예시 자료를 넣고, 첫 관리자를 등록할 설정 코드를 냅니다.

```sh
uv run automaticdb sample
uv run automaticdb setup-code
```

브라우저에서 http://localhost:8710 을 열고 코드를 넣으면 기기를 등록하고 로그인합니다. 비밀번호는 없습니다. 맥의 Touch ID, 휴대전화, 보안 키처럼 지문, 얼굴, PIN으로 본인을 확인하는 기기(패스키)로 들어옵니다.

끄려면 켠 터미널에서 Ctrl+C를 누르거나 `uv run automaticdb stop`을 실행합니다.

## 명령

| 명령 | 하는 일 |
| --- | --- |
| `automaticdb start` | PostgreSQL과 미들웨어를 켭니다. `--port`(기본값 8710), `--workers`(기본값 2) |
| `automaticdb stop` | 끕니다 |
| `automaticdb status` | 돌고 있는지와 주소를 보여 줍니다 |
| `automaticdb sample` | 지어낸 예시 자료를 넣습니다 |
| `automaticdb setup-code` | 첫 관리자를 등록할 코드를 냅니다. 15분 안에 한 번만 쓸 수 있습니다 |
| `automaticdb setup-code --recover` | 기기를 모두 잃은 관리자를 되살릴 코드를 냅니다. 예전 기기, 로그인, 토큰은 모두 끊깁니다. 동기화되는 패스키를 막아 두었는데 그런 기기밖에 없으면 `--allow-synced`를 붙입니다. 그러면 막아 둔 설정도 풀립니다 |
| `automaticdb setup-accounts` | 전용 운영체제 계정을 만듭니다(리눅스, 관리자 권한) |

데이터는 macOS에서는 `~/Library/Application Support/AutomaticDB`, 리눅스에서는 `~/.local/share/automaticdb`에 둡니다. 다른 곳에 두려면 `setup-accounts`를 뺀 모든 명령에 `--home`을 적습니다.

### 전용 계정으로 켜기(리눅스)

관리자 권한으로 켜면 DB, 웹, 그리고 사람과 토큰을 바꾸는 집행 프로세스가 서로 다른 전용 운영체제 계정으로 돕니다. 여럿이 쓰는 서버에서는 이렇게 켭니다. 데이터는 `/var/lib/automaticdb`에 둡니다. 프로그램은 모든 계정이 읽을 수 있는 폴더(예: `/opt`)에 설치합니다.

```sh
sudo automaticdb setup-accounts
sudo automaticdb start
sudo automaticdb setup-code   # 다른 터미널에서
```

보통 사용자로 켜면 모두 그 사용자의 계정으로 돕니다. 이때는 같은 계정으로 켠 다른 프로그램도 데이터를 읽고 바꿀 수 있습니다.

## 로그인과 토큰

- **기기는 둘 이상 등록하세요.** 하나를 잃어버려도 다른 것으로 들어옵니다. 같은 계정으로 동기화되는 기기들은 하나로 세므로, 둘째는 보안 키나 다른 계정의 기기로 하세요. 기기를 지우거나, 토큰을 발급하거나, 설정을 바꾸는 일은 쓸 수 있는 기기가 둘 이상일 때만 됩니다.
- **되돌리기 어려운 변경은 기기로 다시 확인합니다.** 로그인해 두었어도 그때마다 묻습니다.
- 30분 동안 쓰지 않거나 로그인한 지 12시간이 지나면 다시 로그인합니다.
- iCloud 키체인처럼 여러 기기로 동기화되는 패스키를 받지 않도록 설정에서 막을 수 있습니다. 동기화되지 않는 기기를 둘 이상 등록한 뒤에 됩니다.
- **프로그램에는 토큰을 줍니다.** 화면에서 볼 수 있는 표와 기한을 골라 발급합니다. 한 번만 보여 주고, 언제든 멈출 수 있습니다. 토큰으로는 내보내기로 정한 컬럼만 보게 되는데, 컬럼마다 내보내기를 정하는 기능이 아직 없어서 지금은 토큰으로 볼 수 있는 표가 없습니다.

## API

`http://localhost:8710`에서 받고, 이 PC에서만 열립니다. 요청의 모양은 `/v1/openapi.json`에 있습니다. 프로그램은 `Authorization: Bearer` 헤더에 토큰을 실어 부릅니다.

| 주소 | 답 |
| --- | --- |
| `GET /v1/health` | 버전과 상태. 로그인하지 않아도 답합니다 |
| `GET /v1/tables` | 표의 목록 |
| `GET /v1/tables/{name}` | 표와 컬럼의 이름, 뜻, 단위, 타입 |
| `POST /v1/query` | 조건에 맞는 행. SQL은 받지 않습니다 |
| `/v1/admin/...` | 기기, 토큰, 설정. 화면에서 로그인한 사람만 부릅니다 |

모든 답에는 `request_id`와 `ok`가 있습니다. `ok`가 `false`이면 `error`에 무엇이 어디에서 틀렸고 어떻게 고치면 되는지가 있습니다. 숫자와 날짜는 글자로 줍니다. 큰 수와 소수가 받는 쪽에서 깎이지 않게 하려는 것입니다.

## 만들려는 것

- 표 데이터를 받아, 사람이 확정한 스키마에 맞춰 저장합니다.
- 컬럼별 내보내기 설정, 접근 기록, 보존 기간 설정을 둡니다.
- 내 PC 한 대에서 혼자 쓰는 것을 기본으로 하고, 사내 서버에 설치해 여럿이 쓸 수도 있게 합니다.

## 개발

```sh
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest
```

시험은 진짜 PostgreSQL을 임시 폴더에 켜서 합니다. 전용 계정으로 켜는 방식은 리눅스에서 `setup-accounts`를 마친 뒤 관리자 권한으로 `AUTOMATICDB_TEST_DEDICATED=1`을 적고 돌립니다. 화면은 `AUTOMATICDB_TEST_BROWSER=chrome`을 적으면 설치해 둔 크롬으로 시험합니다.

| 폴더 | 담은 것 |
| --- | --- |
| `src/automaticdb/` | 미들웨어 코드 |
| `migrations/` | 이 프로그램이 스스로 쓰는 표의 마이그레이션 |
| `tests/` | 자동 시험 |
| `tools/` | 개발할 때 쓰는 도구 |

## 라이선스

[Apache License 2.0](LICENSE). 내려받는 PostgreSQL에는 그쪽의 라이선스가 적용됩니다.
