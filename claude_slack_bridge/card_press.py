"""Question card helpers for one Slack button press."""

def claude_question_parser(bridge, bind):
    """훅 사이드카의 질문 원본(read_askq_sidecar)을 묶은 AskUserQuestion 파서 — preview·잘린 화면은 원본이 있어야 읽힌다."""
    session_id = getattr(bind, 'session_id', None)
    tool = bridge.read_askq_sidecar(session_id) if session_id else None

    def parse(screen):
        return bridge.parse_ask_question(screen, question_tool=tool, session_id=session_id)
    return parse

def claude_question(bridge, screen, bind):
    """열린 AskUserQuestion 화면(텔레그램 승인 카드의 원본). 아니면 None."""
    parsed = claude_question_parser(bridge, bind)(screen)
    return parsed if parsed and parsed.get('kind') == 'question' else None

def apply_claude_question(bridge, transport, bind, signature, number, preview):
    """브릿지 콜백과 같은 순서. preview 상자 화면 = 숫자+재판독+Enter(브릿지 함수), 보통 화면 = 같은 잠금 안에서 서명 재확인 뒤 숫자 1자."""
    parser = claude_question_parser(bridge, bind)
    if preview:
        return transport.select_preview_question_if_matches(signature, number, parser=parser)
    with transport.composer_lock():
        before = parser(transport.capture_pane(80))
        if not before or before.get('signature') != signature:
            return 'changed'
        if before.get('multi') or before.get('preview_layout') or before.get('selected') == before.get('freeform'):  # 이 화면들에선 숫자 1자가 확정이 아니다(체크·커서·입력칸 글자) — 보내지 않는다
            return 'changed'
        if number not in {num for num, _ in before['options']}:
            return 'invalid'
        transport.tmux('send-keys', '-t', transport.resolve_pane_target(), str(number))
    return 'sent'
