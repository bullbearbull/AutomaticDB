"""설치할 수 있는 프로그램. 여기에 적힌 것만 받고, 이름이나 주소를 밖에서 받지 않는다."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Extension:
    key: str
    #: 사람에게 보일 이름.
    name: str
    #: PyPI의 이름.
    package: str
    #: 만든 곳. 이름을 바꾸거나 같은 이름으로 다시 만든 저장소는 번호가 다르다.
    repository: str
    repository_id: str
    owner_id: str
    #: 배포하는 작업과, 그 작업이 도는 가지와 환경.
    workflow: str
    ref: str
    environment: str
    #: 패키지 안에서 설치하고 켜는 방법을 적은 파일.
    manifest: str
    #: 실행하는 명령의 이름.
    program: str
    #: 화면을 여는 토큰을 넘기는 환경 변수.
    token: str


ETL = Extension(
    key="etl",
    name="AutomaticETL",
    package="automaticetl",
    repository="bullbearbull/AutomaticETL",
    repository_id="1469640579",
    owner_id="115724211",
    workflow="release.yml",
    ref="refs/heads/main",
    environment="release",
    manifest="autoetl/extension/manifest.json",
    program="autoetl",
    token="AUTOETL_UI_TOKEN",
)
EXTENSIONS = {one.key: one for one in (ETL,)}
