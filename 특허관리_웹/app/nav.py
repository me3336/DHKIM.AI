"""좌측 메뉴 정의 (base.html 이 사용). 역할이 부족한 메뉴는 숨긴다.

각 항목: (endpoint, 라벨, 최소역할, 아이콘키, 그룹)
WP 들은 자기 블루프린트의 ``<bp>.index`` 엔드포인트만 유지하면 메뉴가 동작한다.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class NavItem:
    endpoint: str
    label: str
    min_role: str
    icon: str
    group: str
    url_prefix: str


NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("dashboard.index", "홈", "viewer", "home", "현황", "/"),
    NavItem("patents.index", "특허 목록", "viewer", "list", "현황", "/patents"),
    NavItem("summary.index", "현황 집계표", "viewer", "table", "현황", "/summary"),
    NavItem("deadlines.index", "기한 관리", "finance", "clock", "비용·기한", "/deadlines"),
    NavItem("ledger.index", "비용 원장", "finance", "receipt", "비용·기한", "/ledger"),
    NavItem("stats.index", "비용 통계·예산", "finance", "chart", "비용·기한", "/stats"),
    NavItem("reconcile.index", "대사", "finance", "scale", "비용·기한", "/reconcile"),
    NavItem("people.index", "발명자·포상", "viewer", "users", "사람·기관", "/people"),
    NavItem("agents.index", "대리인", "viewer", "briefcase", "사람·기관", "/agents"),
    NavItem("imports.index", "엑셀 가져오기/내보내기", "admin", "upload", "관리", "/imports"),
    NavItem("issues.index", "데이터 점검", "admin", "alert", "관리", "/issues"),
    NavItem("history.index", "변경 이력", "admin", "history", "관리", "/history"),
    NavItem("admin.index", "관리자 설정", "admin", "settings", "관리", "/admin"),
)

NAV_GROUPS: tuple[str, ...] = ("현황", "비용·기한", "사람·기관", "관리")
