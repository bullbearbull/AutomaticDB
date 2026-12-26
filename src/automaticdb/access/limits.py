"""로그인과 토큰의 시간과 횟수."""

from __future__ import annotations

from datetime import timedelta

#: 이만큼 쓰지 않으면 다시 로그인한다.
SESSION_IDLE = timedelta(minutes=30)
#: 계속 써도 이만큼 지나면 다시 로그인한다.
SESSION_LONGEST = timedelta(hours=12)
#: 기기에 묻고 답을 기다리는 시간.
LOGIN_ANSWER = timedelta(minutes=5)
CONFIRMATION_ANSWER = timedelta(minutes=2)
REGISTRATION_ANSWER = timedelta(minutes=5)
#: 서버 PC에서 낸 설정 코드를 쓸 수 있는 시간.
SETUP_CODE = timedelta(minutes=15)

#: 한 자리에서 한 사람의 로그인이 이만큼 틀리면 막는다.
LOGIN_FAILURES = 10
LOGIN_BLOCK = timedelta(minutes=15)

#: 이만큼 쓰지 않은 토큰은 받지 않는다.
TOKEN_IDLE = timedelta(days=60)
#: 넣는 토큰의 기한이 이만큼 남으면 답에 알린다.
TOKEN_ENDS_SOON = timedelta(days=14)

#: 한 사람이 등록할 수 있는 기기.
MOST_DEVICES = 20
#: 기기가 이만큼 있어야 되돌리기 어려운 변경을 한다. 하나뿐이면 잃어버렸을 때 막을 길이 없다.
DEVICES_FOR_CHANGE = 2

#: 웹이 집행의 답을 기다리는 시간. 집행은 웹이 이미 포기한 일을 뒤늦게 하지 않는다.
JOB_WAIT = timedelta(seconds=10)
JOB_STALE = timedelta(seconds=8)
#: 표를 만들고 바꾸는 일은 값을 모두 읽느라 더 걸릴 수 있다.
SCHEMA_WAIT = timedelta(seconds=60)
