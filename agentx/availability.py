"""Safe machine-readable errors for an in-role handoff."""

from contextvars import ContextVar
import re


# The engine owns the roster, but only the CLI adapter knows whether it can
# interrupt a provider retry. This flag is scoped to one asyncio task.
has_peer = ContextVar("has_peer", default=False)


class Unavailable(RuntimeError):
    """Only the two recognized provider failures may trigger reassignment."""

    def __init__(self, kind: str, *, tokens: int | None = None):
        if kind not in ("quota", "connection"):
            raise ValueError("未知的服务不可用原因")
        self.kind = kind
        self.tokens = tokens if type(tokens) is int and 0 <= tokens < 2**63 else None
        super().__init__(
            "账号额度不足或调用频率受限" if kind == "quota" else "网络连接中断或模型服务暂时不可用"
        )


# Only inspect provider diagnostics supplied by the CLI adapter. Never scan
# serialized events, prompts, model replies, tool transcripts, IDs or headers.
_QUOTA = {
    "insufficientquota", "insufficientbalance", "insufficientcredits", "balanceinsufficient",
    "creditbalancetoolow", "billinghardlimitreached", "ratelimit", "ratelimited",
    "ratelimiterror", "ratelimitexceeded", "toomanyrequests", "resourceexhausted",
    "quotaexceeded", "quotaexhausted", "usagelimitreached", "usagelimitexceeded", "quotaerror",
    "ratelimitreached", "creditsexhausted", "outofcredits",
}
_CONNECTION = {
    "unavailable", "serviceunavailable", "temporarilyunavailable", "apiconnectionerror",
    "connectionerror", "networkerror", "apitimeouterror", "connecttimeout", "readtimeout",
    "requesttimeout", "gatewaytimeout", "badgateway", "overloadederror", "serveroverloaded",
    "internalservererror", "servererror", "upstreamerror", "httpconnectionfailed",
    "responsestreamdisconnected", "streamdisconnected", "connectionreset", "connectionrefused",
    "econnreset", "econnrefused", "etimedout", "eaiagain", "enotfound", "enetunreach", "ehostunreach",
}
_NO_HANDOFF = re.compile(
    r"authenticat|unauthori[sz]ed|authori[sz]ation[_ -](?:failed|denied|required)|"
    r"not logged in|forbidden|permissions?|access[_ -]denied|sandbox|"
    r"(?:bad|missing|invalid|expired)[_ -](?:api[_ -]?key|token|credentials?|grant|argument|request|model|option|parameter)|"
    r"auth[_ -](?:error|failed|required)|model[_ -]not[_ -]found|unknown (?:option|argument|model)|"
    r"(?:api key|credentials?|token) (?:is )?(?:invalid|missing|expired)|"
    r"certificate|cert_verify|ssl error|x509|tls handshake|self.signed|unknown issuer|"
    r"untrusted|context[_ -](?:length|window)|max[_ -](?:turns|budget)|"
    r"cancelled|canceled|interrupted by user|user (?:aborted|interrupted)|aborted by (?:the )?user|"
    r"(?:task|global|command|tool|print)[_ -](?:timeout|timed out)|"
    r"(?:tool|command|tests?|build)[_ -](?:failed|failure|error)|"
    r"认证|鉴权|未登录|权限|沙盒|沙箱|拒绝访问|证书|无效参数|参数错误|模型不存在|"
    r"任务超时|总时限|取消|用户中止|上下文过长|请求参数无效|密钥无效|凭据无效",
    re.I,
)
_PREFIX = re.compile(
    r"^(?:(?:error|fatal|api error|api request failed|request failed|stream error|错误|接口错误)\s*[:：]\s*)+",
    re.I,
)
_HTTP = re.compile(
    r"^(?:exceeded retry limit,\s*last status|unexpected status|(?:http(?:/\d(?:\.\d)?)?\s+)?"
    r"status(?: code)?|http(?:/\d(?:\.\d)?)?|request rejected|response status|状态码)"
    r"[\s:=：(\[]+(\d{3})(?=$|[\s:：,·)\]])",
    re.I,
)
_HTTP_CONFLICT = re.compile(
    r"(?:\bhttp(?:/\d(?:\.\d)?)?(?: status)?[ :=]+|^\s*(?:status[: ]+)?)"
    r"([45]\d{2})(?=\s|[,.:]|$)", re.I | re.M,
)
_BARE_STATUS = re.compile(
    r"^(\d{3})\s+(?:too many requests|payment required|request timeout|internal server error|"
    r"bad gateway|service unavailable|gateway timeout|overloaded|rate limit|insufficient (?:quota|balance))\b",
    re.I,
)
_SDK_STATUS = re.compile(
    r"^(?:api error|api request failed|api returned)\s*[:：]?\s*(\d{3})(?=\s|$|:)", re.I,
)
_LIMIT_MESSAGE = re.compile(
    r"^(?:too many requests|rate[ _-]?limit(?:ed|[ _-](?:exceeded|reached|error))?"
    r"|(?:usage |rate |credit |api |spending )limit (?:reached|exceeded|reset)"
    r"|you(?:'ve| have)? (?:hit|exceeded|reached) (?:your |the )?(?:current )?(?:usage |rate )?(?:quota|limit)"
    r"|(?:your )?(?:credit balance is too low|account has insufficient (?:balance|credits))"
    r"|insufficient[ _-](?:quota|balance|credits|funds)|(?:out of|no remaining) credits|credits exhausted"
    r"|(?:your |api |daily |monthly |available )*quota(?: has been| is)?[ _-](?:exceeded|exhausted|depleted|reached)"
    r"|resource[ _-]exhausted|resource has been exhausted|this request would exceed .{0,60}rate limit)\b"
    r"|^(?:当前|本次|模型|服务|账户|账号|订阅|套餐|本月|今日|API|可用|剩余|请求|调用|的)*\s*"
    r"(?:(?:余额|额度|配额|用量|次数|积分|限额)(?:已|已被)?(?:不足|用完|耗尽|超出|超限|达到上限|达上限|为零)"
    r"|(?:已)?(?:超出|超过|达到)(?:了|当前|剩余|可用|模型|账户|账号|调用|请求)*(?:配额|额度|用量|限额|频率限制)"
    r"|(?:频率|速率)(?:过高|受限|限制|超限)|过于频繁|太频繁|(?:已被|触发|正在)?限流)",
    re.I,
)
_NETWORK_MESSAGE = re.compile(
    r"^(?:(?:api[ _-]?)?connection[ _-](?:failed|error|refused|reset|lost|closed|aborted|timed out|timeout|interrupted)"
    r"|(?:network|internet)(?: is)? (?:error|unreachable|unavailable|disconnected|down)"
    r"|(?:unable|failed) to connect|could not connect|cannot connect|error connecting to (?:the )?(?:server|api)"
    r"|(?:api |upstream )?(?:request|connect|read|gateway) (?:timed out|timeout)"
    r"|(?:server|service|upstream|api)(?: is)? (?:temporarily )?(?:unavailable|overloaded)"
    r"|bad gateway|internal server error|overloaded[ _-]error|upstream (?:connect error|error|timeout|timed out)"
    r"|stream disconnected before completion|error sending request for url|socket hang up"
    r"|dns (?:lookup|resolution) failed|temporary failure in name resolution"
    r"|(?:(?:getaddrinfo|connect|read) )?(?:ECONNRESET|ECONNREFUSED|ETIMEDOUT|EAI_AGAIN|ENOTFOUND|ENETUNREACH|EHOSTUNREACH)"
    r"|dial tcp .{0,160}(?:i/o timeout|connection refused|no such host))\b"
    r"|^(?:上游|模型|API|远程|服务器|服务端|的|网络|与服务器的)*\s*"
    r"(?:(?:连接|网络|通信)(?:已|被|意外)?(?:失败|错误|超时|断开|中断|重置|被拒绝|异常|不可用|不可达)"
    r"|(?:请求|读取)超时"
    r"|(?:服务|服务器|网关)(?:暂时|暂|当前)?(?:不可用|过载|繁忙|超时)|无法连接|网络不通|断网)",
    re.I,
)


def _status(code: int) -> str | None:
    if code in (402, 429):
        return "quota"
    if code in (408, 500, 502, 503, 504, 529):
        return "connection"
    return None


def blocked(text: str) -> bool:
    """A contradictory diagnostic anywhere vetoes a handoff, never enables one."""
    return (len(text) > 32768 or bool(_NO_HANDOFF.search(text))
            or any(not _status(int(match[1])) for match in _HTTP_CONFLICT.finditer(text)))


def _message_kind(text: str) -> str | None:
    line = _PREFIX.sub("", text.strip()).strip()
    status = _HTTP.match(line) or _BARE_STATUS.match(line) or _SDK_STATUS.match(text.strip())
    if status:
        return _status(int(status[1]))
    rpc = re.match(r"^rpc error: code = (\w+)\b", line, re.I)
    if rpc:
        line = rpc[1]
    tag = re.sub(r"[_ -]", "", line.lower())
    if tag in _QUOTA:
        return "quota"
    if tag in _CONNECTION and (tag != "unavailable" or rpc):
        return "connection"
    if _LIMIT_MESSAGE.match(line):
        return "quota"
    if _NETWORK_MESSAGE.match(line):
        return "connection"
    return None


def provider_kind(detail, event: dict) -> str | None:
    """Interpret only a failed protocol envelope and its dedicated error fields."""
    codes = [event.get(key) for key in (
        "api_error_status", "api_error_type", "error_code", "error_type", "status_code", "http_status",
        "codex_error_info", "codexErrorInfo", "code", "statusCode", "httpStatusCode",
    )]
    messages = []
    # An HTTP SDK may wrap the provider's error in its own error object.
    for _ in range(3):
        if isinstance(detail, str):
            messages.append(detail)
            break
        if not isinstance(detail, dict):
            break
        codes.extend(detail.get(key) for key in (
            "type", "code", "status", "status_code", "statusCode", "http_status", "httpStatusCode",
            "codex_error_info", "codexErrorInfo",
        ))
        if isinstance(detail.get("message"), str):
            messages.append(detail["message"])
        detail = detail.get("error")
    kinds = set()
    for code in codes:
        if type(code) is int or (isinstance(code, str) and re.fullmatch(r"\d{3}", code)):
            if 400 <= int(code) <= 599:
                if not (kind := _status(int(code))):
                    return None
                kinds.add(kind)
        elif isinstance(code, str):
            if blocked(code):
                return None
            tag = re.sub(r"[_ -]", "", code.lower())
            if tag in {"aborted", "interrupted", "turnaborted", "modelnotfound", "invalidparams"}:
                return None
            if tag in _QUOTA:
                kinds.add("quota")
            elif tag in _CONNECTION:
                kinds.add("connection")
    for message in messages:
        if blocked(message):
            return None
        line = message[:2048].strip().partition("\n")[0]
        if kind := _message_kind(line):
            kinds.add(kind)
    if "quota" in kinds:
        return "quota"
    return "connection" if "connection" in kinds else None


def stderr_kind(stderr: bytes) -> str | None:
    """An unstructured failure is eligible only as a standalone diagnostic."""
    line = re.sub(r"\x1b\[[\d;]*m", "", stderr.decode("utf-8", "replace")).strip()
    if len(line) > 2048 or len(line.splitlines()) != 1 or blocked(line):
        return None
    return _message_kind(line)


def network_failure(exc: ConnectionError) -> bool:
    # A broken local stdin/stdout pipe does not imply a provider outage.
    return not isinstance(exc, BrokenPipeError) and not blocked(str(exc))
