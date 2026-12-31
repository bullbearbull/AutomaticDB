"""어느 버전을 권할지 고르는 차례. 높낮이는 글자가 아니라 파이썬의 버전 규칙(PEP 440)으로 견준다."""

from __future__ import annotations

from packaging.version import Version

from automaticdb.extension.shop import Release

#: 이 AutomaticDB와 맞는 것이 나올 때까지, 정식판과 시험판을 저마다 이만큼만 본다.
_MOST = 5


def in_order(
    releases: list[Release], installed: Version | None, *, again: bool = False
) -> list[Release]:
    """먼저 볼 차례대로. 정식판을 시험판보다 먼저 보고, 설치한 것보다 낮추지 않는다.

    정식판을 쓰는 사람에게는 시험판을 권하지 않는다. `again`이면 설치한 것과 같은 버전도 넣는다.
    """

    def is_higher(version: Version) -> bool:
        return installed is None or version > installed or (again and version == installed)

    usable = sorted(
        (
            one
            for one in releases
            if not one.withdrawn and not one.version.is_devrelease and is_higher(one.version)
        ),
        key=lambda one: one.version,
        reverse=True,
    )
    stable = [one for one in usable if not one.version.is_prerelease]
    trial = [one for one in usable if one.version.is_prerelease]
    if installed is not None and not installed.is_prerelease:
        trial = []
    return stable[:_MOST] + trial[:_MOST]
