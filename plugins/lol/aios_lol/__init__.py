"""롤 솔랭 휴면 플러그인: Riot API(읽기만)로 티어와 경기 시각을 받아 휴면까지 남은 일수를 /lol 화면과 개요 카드에 보여 준다.
키는 secrets/riot_api_key.txt. 폴더를 지우면 화면·카드·주기 작업이 사라진다."""
from . import lol

MODULES = [lol]
