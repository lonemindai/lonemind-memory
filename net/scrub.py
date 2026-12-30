"""Blank secret shapes and card, bank and ID numbers before anything is stored (S5, S40).

Shape checks only: a secret with no known format and no label passes. See MISSES.md.
The same function runs in the client (before sending) and in the service.
"""
import re

MARK = "[blanked: {}]"
_DONE = "[blanked"


def _mark(kind, found):
    found.append(kind)
    return MARK.format(kind)


# Known formats: the whole match is the secret.
_FORMATS = [
    ("private key", r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)"),
    ("key", r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}"),
    ("key", r"(?<![A-Za-z0-9])(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),
    ("key", r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])"),
    ("key", r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{30,}"),
    ("token", r"(?<![A-Za-z0-9])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"),
    ("token", r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{30,}"),
    ("token", r"(?<![A-Za-z0-9])glpat-[A-Za-z0-9_-]{18,}"),
    ("token", r"(?<![A-Za-z0-9])xox[abeoprs]-[A-Za-z0-9-]{10,}"),
    ("token", r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}"),
    ("token", r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{30,}"),
    ("key", r"(?<![A-Za-z0-9])tskey-[A-Za-z0-9-]{16,}"),
    ("key", r"(?<![A-Za-z0-9])SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
    ("token", r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ("token", r"(?<![A-Za-z0-9])[MNO][A-Za-z0-9_-]{23,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}"),
]
_FORMATS = [(k, re.compile(p, re.S)) for k, p in _FORMATS]

_URL = re.compile(r"(?<![A-Za-z0-9])([a-z][a-z0-9+.-]*://[^\s/:@]*:)([^\s/]+)(@)", re.I)
_COOKIE = re.compile(r"^([ \t>*-]*(?:set-)?cookie[\"']?[ \t]*:[ \t]*)(?=\S)(.+)$", re.I | re.M)
# A cookie header inside a longer line (curl -H '...'): only when a name=value pair follows, to the end of the line.
_COOKIE_MID = re.compile(r"(?<![A-Za-z])((?:set-)?cookie[\"']?[ \t]*:[ \t]*)(?=[^\s;=]+=)(.+)$", re.I | re.M)
_AUTH = re.compile(r"(authorization[\"']?[ \t]*[:=][ \t]*[\"']?(?:bearer|basic|token|bot)?[ \t]*)([A-Za-z0-9._~+/=-]{8,})", re.I)
_BEARER = re.compile(r"(\bbearer[ \t]+)([A-Za-z0-9._~+/-]{16,}=*)", re.I)

# Labels. STRONG: whatever follows ':' or '=' on the line is the secret.
# WEAK (token, session, cookie): only a value that looks like a secret, so "token: 5 minutes" stays.
_STRONG = (r"(?:password|passwd|passcode|passphrase|pwd|pw|recovery[ _-]?(?:codes?|keys?|phrase)|"
           r"backup[ _-]?codes?|2fa[ _-]?codes?|client[ _-]?secret|secret[ _-]?key|secret|"
           r"api[ _-]?key|access[ _-]?key|private[ _-]?key)")
_WEAK = r"(?:(?:access|auth|refresh|api|bot|gateway|session)[ _-]?token|token|session[ _-]?id|cookie|pin)"
_SEP = r"([\"'`*_]{0,3}[ \t]*(?::=|[:=]|=>)[ \t]*)"
# A label stands alone, or is one of the long words glued to other letters (PGPASSWORD, dbPassword, apiToken).
_START = (r"(?:(?<![A-Za-z])|(?=(?:password|passwd|passcode|passphrase|secret|token|api[ _-]?key|access[ _-]?key|"
          r"private[ _-]?key|session[ _-]?id)))")
_L_STRONG = re.compile(_START + r"(" + _STRONG + r")" + _SEP + r"(?=\S)([^\r\n]+)", re.I)
_L_WEAK = re.compile(_START + r"(" + _WEAK + r")" + _SEP + r"([\"']?)([^\s\"',;]+)", re.I)
# A value inside a pair of quotes is one value, spaces and all.
_IN_QUOTES = r"(?<=\")[^\"\r\n]+(?=\")|(?<=')[^'\r\n]+(?=')"
# A value after a command flag, with a space and no ':' or '='.
_FLAG = re.compile(r"(?<![A-Za-z0-9-])(--(?:[a-z]+-)?(?:password|passwd|passphrase|secret|token|api-?key|secret-key|"
                   r"access-key|private-key)[ \t]+)([\"']?)((?![<$\[-])(?:" + _IN_QUOTES + r")|[^\s\"'<$\[-][^\s\"']*)", re.I)
# An environment name with more after the label (DB_PASSWORD_PROD=, SECRET_KEY_BASE=). Upper case and '=' only.
_ENV = re.compile(r"(?<![A-Za-z0-9_])([A-Z0-9_]*(?:PASSWORD|PASSWD|PASSPHRASE|SECRET|TOKEN|API_?KEY|ACCESS_KEY|PRIVATE_KEY)"
                  r"(?:_[A-Z0-9]+)+[ \t]*=[ \t]*)([\"']?)((?![<$\[/~.])(?:" + _IN_QUOTES + r")|[^\s\"'<$\[/~.][^\s\"']*)")
# Which one it is for: "for admin", "on the router", "(prod)".
# '[' is left out so that a blank already made is never read as these words.
_QUAL = r"(?:[ \t]+(?:for|on|at|of)[ \t]+[^\r\n:=\[]{1,60}?|[ \t]*\([^\r\n()\[]{0,60}\))"
_L_FOR = re.compile(_START + r"(" + _STRONG + r")(" + _QUAL + r")" + _SEP + r"(?=\S)([^\r\n]+)", re.I)
_L_IS = re.compile(_START + r"(" + _STRONG + r"|" + _WEAK + r")(" + _QUAL + r"?[ \t]+(?:is|was)[ \t]+)([\"']?)(" + _IN_QUOTES + r"|[^\s\"',;]+)",
                   re.I)
# A label alone on its line, with the codes on the lines below.
# Words may sit between the label and its colon, and blank lines may come before or between the codes.
_L_BLOCK = re.compile(r"^([^\r\n]*(?<![A-Za-z])(?:recovery|backup|2fa)[ _-]?codes?(?:[ \t]*:?|[^A-Za-z\r\n][^\r\n:]{0,60}:)"
                      r"[ \t]*\r?\n(?:[ \t]*\r?\n){0,2})"
                      r"((?:(?:[ \t]*\r?\n)?[ \t]*(?:[-*]|\d{1,2}[.)])?[ \t]*(?=[A-Za-z0-9 -]*\d)[A-Za-z0-9]{4,}(?:[ -][A-Za-z0-9]{3,}){0,4}[ \t]*(?:\r?\n|$))+)",
                      re.I | re.M)

_CARD = re.compile(r"(?<![A-Za-z0-9_])(?<!\d\.)\d(?:[ -]?\d){12,}(?![A-Za-z0-9_])")  # a whole run of digits
_CARD_PREFIX = re.compile(r"^(?:4(?:\d{12}|\d{15}|\d{18})|(?:5[1-5]\d{2}|222[1-9]|22[3-9]\d|2[3-6]\d{2}|27[01]\d|2720)\d{12}|"
                          r"3[47]\d{13}|3(?:0[0-5]|[68]\d)\d{11}|(?:6011|65\d{2}|64[4-9]\d)\d{12}|35\d{14}|62\d{14,17}|(?:5018|5020|5038|5893|6304|6759|676[1-3])\d{8,15})$")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?(?![A-Za-z0-9])", re.I)
_BANK = re.compile(r"(?<![A-Za-z])((?:bank[ \t]+)?(?:account|acct|routing|aba|sort[ \t-]?code)(?:[ \t]*(?:number|num|no\.?|#))?"
                   r"[\"']?[ \t]*(?:(?:is|[:=#])[ \t]*){0,3})(\d(?:[ -]?\d){5,19})(?![A-Za-z0-9])", re.I)
_SSN = re.compile(r"(?<![A-Za-z0-9-])(?<!\d\.)(?!000|666|9\d\d)\d{3}([-. ])(?!00)\d{2}\1(?!0000)\d{4}(?![A-Za-z0-9-])(?!\.\d)")
_ID = re.compile(r"(?<![A-Za-z])((?:ssn(?: number| no\.?)?|social security(?: number| no\.?)?|passport(?: number| no\.?)?|driver'?s?[ \t]+licen[cs]e(?: number| no\.?)?|"
                 r"national id(?: number)?|tax id|ein|itin)[\"']?[ \t]*(?:(?:is|[:=#])[ \t]*){0,3})(?=[A-Z-]*\d)([A-Z0-9][A-Z0-9-]{5,17})(?![A-Za-z0-9])", re.I)


def _only_mark(rest):
    """True when a value is one blank mark and punctuation, so nothing after the mark is left to hide."""
    rest = rest.lstrip("\"'")
    return rest.startswith(_DONE) and not re.search(r"[A-Za-z0-9]", rest.partition("]")[2])


def _secretish(v):
    """Looks like a credential rather than a word or a count."""
    return len(v) >= 8 and any(c.isdigit() for c in v) and (any(c.isalpha() for c in v) or len(v) >= 12)


def _luhn(digits):
    total = 0
    for i, c in enumerate(reversed(digits)):
        n = int(c) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _is_card(digits):
    return 13 <= len(digits) <= 19 and bool(_CARD_PREFIX.match(digits)) and _luhn(digits)


def _card_shape(sizes):
    """How a card is written: unbroken, in fours, or 4-6-5 / 4-6-4."""
    return (len(sizes) == 1 or sizes in ([4, 6, 5], [4, 6, 4])
            or (len(sizes) >= 4 and set(sizes[:-1]) == {4} and sizes[-1] <= 4))


def _iban_ok(s):
    s = s.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    moved = s[4:] + s[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def scrub(text):
    """Return (clean text, list of the kinds blanked). Running it again changes nothing."""
    found = []
    if not text:
        return text, found
    for kind, pattern in _FORMATS:
        text = pattern.sub(lambda m, k=kind: _mark(k, found), text)

    def keep_head(kind, group):
        def sub(m):
            if _only_mark(m.group(group)):
                return m.group(0)
            whole, start = m.group(0), m.start(0)
            a, b = m.start(group) - start, m.end(group) - start
            return whole[:a] + _mark(kind, found) + whole[b:]
        return sub

    text = _URL.sub(keep_head("password", 2), text)
    text = _COOKIE.sub(keep_head("cookie", 2), text)
    text = _COOKIE_MID.sub(keep_head("cookie", 2), text)
    text = _AUTH.sub(keep_head("token", 2), text)
    text = _BEARER.sub(keep_head("token", 2), text)

    def kind_of(label):
        low = label.lower()
        for word, kind in (("recovery", "recovery code"), ("backup", "recovery code"), ("2fa", "recovery code"),
                           ("pass", "password"), ("pw", "password"), ("cookie", "cookie"), ("token", "token"),
                           ("session", "token"), ("pin", "password")):
            if word in low:
                return kind
        return "key"

    def block(m):
        if m.group(2).lstrip().startswith(_DONE):
            return m.group(0)
        return m.group(1) + _mark("recovery code", found) + "\n"

    text = _L_BLOCK.sub(block, text)

    def strong(m):
        if _only_mark(m.group(3)):
            return m.group(0)
        return m.group(1) + m.group(2) + _mark(kind_of(m.group(1)), found)

    text = _L_STRONG.sub(strong, text)

    def qualified(m):
        if _only_mark(m.group(4)):
            return m.group(0)
        return m.group(1) + m.group(2) + m.group(3) + _mark(kind_of(m.group(1)), found)

    text = _L_FOR.sub(qualified, text)

    def weak(m):
        value = m.group(4)
        if value.startswith(_DONE) or not _secretish(value):
            return m.group(0)
        return m.group(1) + m.group(2) + m.group(3) + _mark(kind_of(m.group(1)), found)

    text = _L_WEAK.sub(weak, text)

    def said(m):
        value = m.group(4).rstrip(".")
        quoted = bool(m.group(3))
        symbolic = len(value) >= 6 and any(not c.isalpha() for c in value) and any(c.isalnum() for c in value)
        if value.startswith(_DONE) or not (quoted or symbolic):
            return m.group(0)
        return m.group(1) + m.group(2) + m.group(3) + _mark(kind_of(m.group(1)), found) + m.group(4)[len(value):]

    text = _L_IS.sub(said, text)

    def flag(m):
        value = m.group(3)
        if len(value) < 6 or value.isalpha():  # "the --password flag"
            return m.group(0)
        return m.group(1) + m.group(2) + _mark(kind_of(m.group(1)), found)

    text = _FLAG.sub(flag, text)

    def env(m):
        value = m.group(3)
        if len(value) < 6 or value.isalpha():  # "TOKEN_TTL=300", "PASSWORD_POLICY=strict"
            return m.group(0)
        return m.group(1) + m.group(2) + _mark(kind_of(m.group(1)), found)

    text = _ENV.sub(env, text)

    def card(m):
        # The run may hold an expiry date, a security code or a count beside the card, so parts of it are tried too.
        run = m.group(0)
        groups = list(re.finditer(r"\d+", run))
        out, done, i = [], 0, 0
        while i < len(groups):
            for j in range(min(len(groups), i + 19), i, -1):
                part = groups[i:j]
                if ((len(part) == len(groups) or _card_shape([len(g.group()) for g in part]))
                        and _is_card("".join(g.group() for g in part))):
                    out.append(run[done:part[0].start()] + _mark("card number", found))
                    done, i = part[-1].end(), j
                    break
            else:
                i += 1
        return "".join(out) + run[done:]

    def iban(m):
        parts = m.group(0).split(" ")
        for n in range(len(parts), 0, -1):  # words after the number may have been caught with it
            head = " ".join(parts[:n])
            if _iban_ok(head):
                return _mark("bank number", found) + m.group(0)[len(head):]
        return m.group(0)

    text = _IBAN.sub(iban, text)
    text = _CARD.sub(card, text)
    text = _BANK.sub(keep_head("bank number", 2), text)
    text = _SSN.sub(lambda m: _mark("ID number", found), text)
    text = _ID.sub(keep_head("ID number", 2), text)
    return text, found
