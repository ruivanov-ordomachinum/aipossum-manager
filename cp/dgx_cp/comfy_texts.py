"""Тексты страниц прокси ComfyUI (:8444). Они живут вне дашборда, словарей интерфейса там нет, поэтому переводы здесь.

Язык: настройка пользователя → Accept-Language браузера → английский (агентам с ключом — всегда английский).
"""
from __future__ import annotations

LANGS = ("en", "de", "fr", "es", "it", "pt", "ru", "zh", "ja", "ko")

TEXTS: dict[str, dict[str, str]] = {
    "login": {
        "en": "Sign in to the manager dashboard first, or use an access key",
        "de": "Melden Sie sich zuerst im Dashboard des Managers an oder verwenden Sie einen Zugriffsschlüssel",
        "fr": "Connectez-vous d'abord au tableau de bord du gestionnaire ou utilisez une clé d'accès",
        "es": "Inicie sesión primero en el panel del gestor o use una clave de acceso",
        "it": "Accedi prima alla dashboard del gestore oppure usa una chiave di accesso",
        "pt": "Entre primeiro no painel do gerenciador ou use uma chave de acesso",
        "ru": "Нужен вход в дашборд менеджера или ключ доступа",
        "zh": "请先登录管理器控制台，或使用访问密钥",
        "ja": "先にマネージャーのダッシュボードにログインするか、アクセスキーを使用してください",
        "ko": "먼저 매니저 대시보드에 로그인하거나 액세스 키를 사용하세요",
    },
    "login_link": {
        "en": "Sign in to AIPossum Manager",
        "de": "Bei AIPossum Manager anmelden",
        "fr": "Se connecter à AIPossum Manager",
        "es": "Iniciar sesión en AIPossum Manager",
        "it": "Accedi ad AIPossum Manager",
        "pt": "Entrar no AIPossum Manager",
        "ru": "Войти в AIPossum Manager",
        "zh": "登录 AIPossum Manager",
        "ja": "AIPossum Manager にログイン",
        "ko": "AIPossum Manager에 로그인",
    },
    "login_then": {
        "en": "Then open this page again.",
        "de": "Öffnen Sie danach diese Seite erneut.",
        "fr": "Ouvrez ensuite de nouveau cette page.",
        "es": "Después vuelva a abrir esta página.",
        "it": "Poi riapri questa pagina.",
        "pt": "Depois abra esta página novamente.",
        "ru": "Затем откройте эту страницу снова.",
        "zh": "然后重新打开此页面。",
        "ja": "その後、このページをもう一度開いてください。",
        "ko": "그런 다음 이 페이지를 다시 여세요.",
    },
    "key_invalid": {
        "en": "The key is not valid, was revoked or has expired",
        "de": "Der Schlüssel ist ungültig, widerrufen oder abgelaufen",
        "fr": "La clé n'est pas valide, a été révoquée ou a expiré",
        "es": "La clave no es válida, fue revocada o ha caducado",
        "it": "La chiave non è valida, è stata revocata o è scaduta",
        "pt": "A chave é inválida, foi revogada ou expirou",
        "ru": "Ключ недействителен, отозван или истёк",
        "zh": "密钥无效、已被吊销或已过期",
        "ja": "キーが無効か、取り消されたか、有効期限が切れています",
        "ko": "키가 유효하지 않거나 폐기되었거나 만료되었습니다",
    },
    "key_denied": {
        "en": "An agent key cannot use {what}",
        "de": "Ein Agentenschlüssel darf {what} nicht verwenden",
        "fr": "Une clé d'agent ne peut pas utiliser {what}",
        "es": "Una clave de agente no puede usar {what}",
        "it": "Una chiave agente non può usare {what}",
        "pt": "Uma chave de agente não pode usar {what}",
        "ru": "Ключу агента недоступно: {what}",
        "zh": "智能体密钥不能使用 {what}",
        "ja": "エージェントキーでは {what} を使用できません",
        "ko": "에이전트 키로는 {what}을(를) 사용할 수 없습니다",
    },
    "role": {
        "en": "ComfyUI is available to operators and administrators",
        "de": "ComfyUI ist für Operatoren und Administratoren verfügbar",
        "fr": "ComfyUI est réservé aux opérateurs et aux administrateurs",
        "es": "ComfyUI está disponible para operadores y administradores",
        "it": "ComfyUI è disponibile per operatori e amministratori",
        "pt": "O ComfyUI está disponível para operadores e administradores",
        "ru": "ComfyUI доступен операторам и администраторам",
        "zh": "ComfyUI 仅供操作员和管理员使用",
        "ja": "ComfyUI はオペレーターと管理者が利用できます",
        "ko": "ComfyUI는 운영자와 관리자가 사용할 수 있습니다",
    },
    "origin": {
        "en": "The request came from another site (Origin)",
        "de": "Die Anfrage kam von einer anderen Website (Origin)",
        "fr": "La requête provient d'un autre site (Origin)",
        "es": "La solicitud procede de otro sitio (Origin)",
        "it": "La richiesta proviene da un altro sito (Origin)",
        "pt": "A solicitação veio de outro site (Origin)",
        "ru": "Запрос с чужой страницы (Origin)",
        "zh": "请求来自其他网站 (Origin)",
        "ja": "リクエストが別のサイトから送信されました (Origin)",
        "ko": "다른 사이트에서 온 요청입니다 (Origin)",
    },
    "not_found": {
        "en": "ComfyUI “{name}” not found",
        "de": "ComfyUI „{name}“ nicht gefunden",
        "fr": "ComfyUI « {name} » introuvable",
        "es": "No se encontró ComfyUI «{name}»",
        "it": "ComfyUI “{name}” non trovato",
        "pt": "ComfyUI “{name}” não encontrado",
        "ru": "ComfyUI «{name}» не найден",
        "zh": "未找到 ComfyUI“{name}”",
        "ja": "ComfyUI「{name}」が見つかりません",
        "ko": "ComfyUI ‘{name}’을(를) 찾을 수 없습니다",
    },
    "not_running": {
        "en": "ComfyUI “{name}” is not running (status {status}). Start it on the Models page",
        "de": "ComfyUI „{name}“ läuft nicht (Status {status}). Starten Sie es auf der Seite „Modelle“",
        "fr": "ComfyUI « {name} » n'est pas démarré (état {status}). Démarrez-le sur la page « Modèles »",
        "es": "ComfyUI «{name}» no está en marcha (estado {status}). Inícielo en la página «Modelos»",
        "it": "ComfyUI “{name}” non è in esecuzione (stato {status}). Avvialo nella pagina “Modelli”",
        "pt": "ComfyUI “{name}” não está em execução (status {status}). Inicie-o na página “Modelos”",
        "ru": "ComfyUI «{name}» не запущен (статус {status}). Запустите его на странице «Модели»",
        "zh": "ComfyUI“{name}”未运行（状态 {status}）。请在“模型”页面启动",
        "ja": "ComfyUI「{name}」は起動していません（状態 {status}）。「モデル」ページで起動してください",
        "ko": "ComfyUI ‘{name}’이(가) 실행 중이 아닙니다 (상태 {status}). ‘모델’ 페이지에서 시작하세요",
    },
    "no_answer": {
        "en": "ComfyUI “{name}” does not respond: {error}",
        "de": "ComfyUI „{name}“ antwortet nicht: {error}",
        "fr": "ComfyUI « {name} » ne répond pas : {error}",
        "es": "ComfyUI «{name}» no responde: {error}",
        "it": "ComfyUI “{name}” non risponde: {error}",
        "pt": "ComfyUI “{name}” não responde: {error}",
        "ru": "ComfyUI «{name}» не отвечает: {error}",
        "zh": "ComfyUI“{name}”没有响应：{error}",
        "ja": "ComfyUI「{name}」が応答しません: {error}",
        "ko": "ComfyUI ‘{name}’이(가) 응답하지 않습니다: {error}",
    },
    "too_big": {
        "en": "The request is larger than 512 MB",
        "de": "Die Anfrage ist größer als 512 MB",
        "fr": "La requête dépasse 512 Mo",
        "es": "La solicitud supera los 512 MB",
        "it": "La richiesta supera i 512 MB",
        "pt": "A solicitação é maior que 512 MB",
        "ru": "Тело запроса больше 512 МБ",
        "zh": "请求大于 512 MB",
        "ja": "リクエストが 512 MB を超えています",
        "ko": "요청이 512MB를 초과합니다",
    },
    "none": {
        "en": "There is no ComfyUI yet",
        "de": "Es gibt noch kein ComfyUI",
        "fr": "Aucun ComfyUI pour l'instant",
        "es": "Todavía no hay ningún ComfyUI",
        "it": "Non c'è ancora nessun ComfyUI",
        "pt": "Ainda não há nenhum ComfyUI",
        "ru": "Экземпляров ComfyUI пока нет",
        "zh": "还没有 ComfyUI",
        "ja": "ComfyUI はまだありません",
        "ko": "아직 ComfyUI가 없습니다",
    },
}


def from_header(accept_language: str) -> str:
    """Первый поддерживаемый язык из Accept-Language (по весу q); ничего подходящего — английский."""
    best = []
    for i, part in enumerate(accept_language.split(",")):
        tag, _, q = part.strip().partition(";")
        try:
            weight = float(q.strip()[2:]) if q.strip().startswith("q=") else 1.0
        except ValueError:
            weight = 0.0
        lang = tag.split("-")[0].lower()
        if lang in LANGS and weight > 0:
            best.append((-weight, i, lang))
    return min(best)[2] if best else "en"


def text(key: str, lang: str, **values: object) -> str:
    return TEXTS[key][lang if lang in LANGS else "en"].format(**values)
