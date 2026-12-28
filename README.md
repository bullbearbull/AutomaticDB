# AutomaticDB

PostgreSQL 앞에 두는 데이터 미들웨어입니다. 사람도 프로그램도 DB에 직접 붙지 않고, 이 미들웨어를 거쳐 데이터를 넣고 조회합니다.

> **개발 초기입니다.** 지금은 설치해서 켜고, 로그인해서 CSV 파일을 표로 넣고, 고치고, 조회하는 데까지 됩니다. 프로그램도 토큰으로 자료를 넣습니다. 백업과 접근 기록이 아직 없으니, 잃거나 새면 안 되는 자료에는 쓰지 마세요.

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
| `automaticdb start` | PostgreSQL과 미들웨어를 켭니다. `--port`(기본값 8710), `--workers`(기본값 2), `--timezone`(답의 시각에 붙일 시간대. 기본값은 이 PC의 것) |
| `automaticdb stop` | 끕니다 |
| `automaticdb status` | 돌고 있는지와 주소를 보여 줍니다 |
| `automaticdb sample` | 지어낸 예시 자료를 넣습니다 |
| `automaticdb setup-code` | 첫 관리자를 등록할 코드를 냅니다. 15분 안에 한 번만 쓸 수 있습니다 |
| `automaticdb setup-code --recover` | 기기를 모두 잃은 관리자를 되살릴 코드를 냅니다. 예전 기기, 로그인, 토큰은 모두 끊깁니다. 동기화되는 패스키를 막아 두었는데 그런 기기밖에 없으면 `--allow-synced`를 붙입니다. 그러면 막아 둔 설정도 풀립니다 |
| `automaticdb number-key` | 가린 번호를 여는 열쇠를 글자로 보여 줍니다. 다른 곳에 적어 둡니다 |
| `automaticdb number-key --restore` | 적어 둔 열쇠를 되살립니다 |
| `automaticdb setup-accounts` | 전용 운영체제 계정을 만듭니다(리눅스, 관리자 권한) |

데이터는 macOS에서는 `~/Library/Application Support/AutomaticDB`, 리눅스에서는 `~/.local/share/automaticdb`에 둡니다. 다른 곳에 두려면 `setup-accounts`를 뺀 모든 명령에 `--home`을 적습니다.

### 전용 계정으로 켜기(리눅스)

관리자 권한으로 켜면 DB, 웹, 그리고 사람, 토큰, 표의 모양을 바꾸는 집행 프로세스가 서로 다른 전용 운영체제 계정으로 돕니다. 여럿이 쓰는 서버에서는 이렇게 켭니다. 데이터는 `/var/lib/automaticdb`에 둡니다. 프로그램은 모든 계정이 읽을 수 있는 폴더(예: `/opt`)에 설치합니다.

```sh
sudo automaticdb setup-accounts
sudo automaticdb start
sudo automaticdb setup-code   # 다른 터미널에서
```

보통 사용자로 켜면 모두 그 사용자의 계정으로 돕니다. 이때는 같은 계정으로 켠 다른 프로그램도 데이터를 읽고 바꿀 수 있고, 가린 번호를 여는 열쇠도 읽을 수 있습니다.

## 표에 넣기

화면의 '넣기'에서 CSV 파일을 고르면 다음 차례로 합니다. 넣기를 누르기 전까지 표의 행은 그대로입니다.

1. **읽어 봅니다.** 인코딩(UTF-8, CP949, UTF-16)과 칸을 나누는 글자를 알아내고, 열마다 타입과 이름을 권합니다. 파일은 한 번에 50MB까지 받습니다.
2. **넣을 곳을 정합니다.** 새 표이면 이름, 한 줄의 뜻, 줄을 구분하는 키, 누구의 정보인지를 사람이 확정합니다. 이미 있는 표이면 열마다 넣을 컬럼을 고릅니다. 지난번에 고른 것은 기억합니다.
3. **검사합니다.** 몇 행이 더해지고 바뀌고 지워지는지, 어느 줄이 왜 틀렸는지 보여 줍니다. 틀린 행이 많거나 지워지는 행이 많으면 확인을 받고, 그 뒤에 표가 달라졌으면 다시 검사합니다.
4. **넣습니다.** 넣은 뒤에도 파일 단위로 되돌릴 수 있습니다. 뒤에 넣은 파일에 같은 행이 있었으면 뒤의 것부터 되돌립니다.

짐작해서 고치지 않습니다. 칸 수가 제목과 다른 행, 타입에 맞지 않는 값(숫자 컬럼에 온 `007` 등), 비면 안 되는 칸이 빈 행은 넣지 않고 줄 번호로 알려 줍니다. 받은 값은 오류 메시지와 로그에 적지 않습니다.

표를 만든 뒤에도 '표 바꾸기'에서 뜻, 단위, 이름, 타입을 바꾸고, 컬럼을 더하고, 다른 표와 잇습니다. 숨긴 표와 컬럼은 30일이 지나야 지울 수 있고, 그 전에는 되살릴 수 있습니다.

### 주민등록번호와 카드번호

주민등록번호, 외국인등록번호, 여권번호, 운전면허번호, 개인통관고유부호, 카드번호, 계좌번호가 든 열은 사람이 고르면 `[주민등록번호]`처럼 가려서 저장합니다. 원래 값은 암호화해서 따로 두고, 관리자가 기기로 확인했을 때만 보여 줍니다. 누가 어느 행을 봤는지 남습니다.

- 주민등록번호, 외국인등록번호, 카드번호, 운전면허번호의 모양이 보이는데 고르지 않은 열이 있으면 넣지 않고 묻습니다. 모양으로 찾으므로 놓치는 것이 있을 수 있습니다. 여권번호, 통관부호, 계좌번호는 제목으로만 권합니다.
- **여는 열쇠를 따로 적어 두세요.** 열쇠는 데이터 폴더의 `keys`에 있습니다. PC가 망가지면 원래 값을 다시 볼 수 없으니, `automaticdb number-key`로 나온 글자를 종이나 암호 관리 프로그램에 옮겨 두세요.
- 데이터 폴더를 복사해 둘 때 `keys`는 빼고, 적어 둔 열쇠도 같은 곳에 두지 마세요. 함께 새면 가린 뜻이 없습니다.

## 프로그램이 넣기

자료를 모으는 프로그램은 **넣기 전용 토큰**으로 자료를 보냅니다. 이 토큰으로는 조회도, 표를 바꾸는 일도 하지 못합니다.

1. '토큰'에서 쓰임을 '넣기 전용'으로 고르고, 프로그램이 부를 표의 이름을 적어 발급합니다. 아직 없는 표의 이름도 됩니다.
2. 프로그램이 처음 보낸 자료는 들어가지 않고 '프로그램 자료'에 뜹니다. 관리자가 새 표로 만들지 이미 있는 표에 넣을지, 컬럼마다 이름, 타입, 키, 등급을 정합니다. 긴 숫자가 주민등록번호처럼 보이는 금액 컬럼은 이때 '그런 번호가 아님'으로 정하면 멈추지 않습니다.
3. 프로그램이 같은 것을 다시 보내면 들어갑니다. 그다음부터는 묻지 않습니다. 처음 보는 컬럼이 오면 다시 묻습니다.

보내는 방법은 셋입니다.

- **더하기(`append`)**: 새 행만 넣습니다.
- **덮어쓰기(`upsert`)**: `primary_key`가 같은 행은 바꾸고, 없는 행은 더합니다.
- **묶음마다 바꾸기(`replace`)**: 지역과 달이 같은 거래처럼 행마다 키가 없는 자료에 씁니다. 보낸 행에 나온 `upsert_keys`의 값마다, 표에서 그 값이 같은 행을 모두 새것으로 바꿉니다. 보내지 않은 묶음은 그대로이고, 똑같은 행이 여럿이면 여럿 그대로 넣습니다. `primary_key`는 `[]`로 적고, 한 묶음은 한 조각에 모두 담아 보냅니다. 보낸 묶음에서 지울 행이 전체에서나 한 묶음에서 100개와 20%를 모두 넘으면 멈추고 사람에게 묻습니다. 접수번호처럼 고칠 때마다 모든 행에서 바뀌는 컬럼은 화면에서 '새로 낼 때마다 달라짐'으로 정해 두면, 그것만 달라진 행은 세지 않습니다.

틀린 행이 많거나 주민등록번호 같은 모양이 보이면 그 조각만 멈추고 사람이 정하기를 기다립니다. 멈춘 조각의 행은 저장하지 않으므로, 보내는 프로그램이 갖고 있다가 다시 보냅니다. 잘못 들어간 것은 수집 단위로 되돌립니다. 그러면 그 수집의 남은 조각도 받지 않습니다.

같은 번호의 조각은 여러 번 보내도 한 번만 들어가니, 답을 받지 못했으면 그대로 다시 보내면 됩니다. 앞서 수집한 것이 늦게 와도, 더 나중에 수집한 것이 넣었거나 그대로라고 본 행은 덮지 않습니다. 사람이 파일로 넣은 행은 넣은 때로 견줍니다.

아래는 한 행짜리 조각을 보내는 예입니다. 첫 줄이 알림이고, 그 아래에 행을 한 줄에 하나씩 `columns`의 차례대로 적습니다. 값은 글자나 `null`이고, `content_sha256`은 행을 적은 줄들(줄 끝의 `\n`까지)의 SHA-256입니다.

```sh
row='["20261201000123","주요사항보고서"]'
sum=$(printf '%s\n' "$row" | sha256sum | cut -d' ' -f1)
curl http://localhost:8710/v1/batches/pieces \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/x-ndjson" --data-binary @- <<END
{"format_version":"1","source":{"service":"collector","dataset":"filings","run_id":"run_1","piece_no":1,"slice":"all","collected_at":"2026-12-26T09:00:00+09:00","content_sha256":"$sum"},"tables":[{"target_table":"filings","increment_mode":"upsert","primary_key":["rcept_no"],"upsert_keys":["rcept_no"],"rows_read":1,"row_count":1,"columns":[{"target_column":"rcept_no","source_column":"접수번호","type":"text","nullable":false},{"target_column":"report_nm","source_column":"보고서명","type":"text"}]}]}
$row
END
```

한 번에 조각을 100개까지 이어서 보냅니다. 본문은 gzip으로 압축해도 되고(`Content-Encoding: gzip`), 압축한 채로 50MB, 풀어서 1GB까지입니다. 더 큰 조각은 `POST /v1/batches`로 알리고 나눠 보냅니다. 답의 `state`가 `waiting`이면 갖고 있다가 나중에 다시 보내고, `error`가 있으면 거기에 적힌 대로 고치거나 다시 보냅니다. 답에 없는 조각은 처리하지 않은 것입니다.

## 로그인과 토큰

- **기기는 둘 이상 등록하세요.** 하나를 잃어버려도 다른 것으로 들어옵니다. 같은 계정으로 동기화되는 기기들은 하나로 세므로, 둘째는 보안 키나 다른 계정의 기기로 하세요. 기기를 지우거나, 토큰을 발급하거나, 표를 숨기거나, 설정을 바꾸는 일은 쓸 수 있는 기기가 둘 이상일 때만 됩니다.
- **되돌리기 어려운 변경은 기기로 다시 확인합니다.** 로그인해 두었어도 그때마다 묻습니다.
- 30분 동안 쓰지 않거나 로그인한 지 12시간이 지나면 다시 로그인합니다.
- iCloud 키체인처럼 여러 기기로 동기화되는 패스키를 받지 않도록 설정에서 막을 수 있습니다. 동기화되지 않는 기기를 둘 이상 등록한 뒤에 됩니다.
- **프로그램에는 토큰을 줍니다.** 화면에서 쓰임(조회, 넣기 전용)과 표, 기한을 골라 발급합니다. 한 번만 보여 주고, 언제든 멈출 수 있습니다. 조회하는 토큰으로는 내보내기로 정한 컬럼만 보게 되는데, 컬럼마다 내보내기를 정하는 기능이 아직 없어서 지금은 토큰으로 볼 수 있는 표가 없습니다.

## API

`http://localhost:8710`에서 받고, 이 PC에서만 열립니다. 요청의 모양은 `/v1/openapi.json`에 있습니다. 프로그램은 `Authorization: Bearer` 헤더에 토큰을 실어 부릅니다.

| 주소 | 답 |
| --- | --- |
| `GET /v1/health` | 버전과 상태. 로그인하지 않아도 답합니다 |
| `GET /v1/tables` | 표의 목록 |
| `GET /v1/tables/{name}` | 표와 컬럼의 이름, 뜻, 단위, 타입 |
| `POST /v1/query` | 조건에 맞는 행. SQL은 받지 않습니다 |
| `POST /v1/batches/pieces` | 자료의 조각을 100개까지 넣기. 넣기 전용 토큰으로만 부릅니다 |
| `/v1/batches/...` | 큰 조각 하나를 알리고, 나눠 보내고, 끝내고, 결과 보기. 넣기 전용 토큰으로만 부릅니다 |
| `/v1/feeds/...` | 프로그램이 보낸 자료를 확정하고, 멈춘 조각을 정하고, 수집을 되돌리기. 화면에서 로그인한 사람만 부릅니다 |
| `/v1/loads/...` | 파일을 읽어 보고, 넣고, 되돌리기. 화면에서 로그인한 사람만 부릅니다 |
| `/v1/changes` | 표와 컬럼을 바꾸기와 그 기록. 화면에서 로그인한 사람만 부릅니다 |
| `/v1/admin/...` | 기기, 토큰, 설정. 화면에서 로그인한 사람만 부릅니다 |

모든 답에는 `request_id`와 `ok`가 있습니다. `ok`가 `false`이면 `error`에 무엇이 어디에서 틀렸고 어떻게 고치면 되는지가 있습니다. 숫자와 날짜는 글자로 줍니다. 큰 수와 소수가 받는 쪽에서 깎이지 않게 하려는 것입니다. 시각으로 거를 때는 `2026-12-24T09:00:00+09:00`처럼 시간대를 적습니다.

## 만들려는 것

- 컬럼별 내보내기 설정, 접근 기록, 보존 기간 설정, 백업을 둡니다.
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

화면의 글꼴은 SIL Open Font License 1.1이고, 고치지 않은 파일을 그대로 넣었습니다. 전문은 글꼴 옆에 있습니다.

| 글꼴 | 받은 곳 | 전문 |
| --- | --- | --- |
| Hahmlet | [@fontsource-variable/hahmlet](https://www.npmjs.com/package/@fontsource-variable/hahmlet) 6.0.0 | [LICENSE-Hahmlet.txt](src/automaticdb/web/screen/fonts/LICENSE-Hahmlet.txt) |
| IBM Plex Sans KR | [@ibm/plex-sans-kr](https://www.npmjs.com/package/@ibm/plex-sans-kr) 1.1.0 | [LICENSE-IBM-Plex-Sans-KR.txt](src/automaticdb/web/screen/fonts/LICENSE-IBM-Plex-Sans-KR.txt) |
