"""Keep a hand-written config text in step with the form.

A profile imported from FASTER (or with "manual edit" ticked) carries its own server.cfg, basic.cfg and
Arma3Profile text, and that text is what the server reads. Without this module, changing the form did
nothing for those profiles. When a form field changes, only the matching setting is changed in the text;
comments and every other line stay as they are."""
import re

_TOKEN = re.compile(r"\bclass\s+(\w+)[^{};]*\{|(?<![\w.])(\w+)\s*(\[\s*\])?\s*=|\}")
_SKIP = "missions"  # class Missions is handled by configgen.sync_missions


def blank(text, strings=True):
    """Same length as text, with comments (and optionally string contents) replaced by spaces."""
    def sub(mo):
        s = mo.group(0)
        if s[0] == '"' and not strings:
            return s
        return re.sub(r"[^\n]", " ", s)
    return re.sub(r'"(?:[^"\n]|"")*"|//[^\n]*|/\*.*?\*/', sub, text, flags=re.S)


class Parsed:
    def __init__(self):
        self.values = {}   # path tuple (lower case) -> (statement start, value start, value end, end after ;, name)
        self.classes = {}  # path tuple -> (start of "class", position of the closing brace, end after ;, name)


def parse(text):
    """Settings and classes in a config text, or None when the braces do not add up."""
    code, out, stack, i = blank(text), Parsed(), [], 0
    while True:
        m = _TOKEN.search(code, i)
        if not m:
            return None if stack else out
        path = tuple(n.lower() for _, n in stack)
        if m.group(1):
            stack.append((m.start(), m.group(1)))
            i = m.end()
        elif m.group(2):
            depth, e = 0, m.end()
            while e < len(code) and not (code[e] == ";" and depth == 0):
                depth += {"{": 1, "}": -1}.get(code[e], 0)
                if depth < 0:
                    return None  # no ';' before the class ends
                e += 1
            if e >= len(code):
                return None
            out.values[path + (m.group(2).lower(),)] = (m.start(), m.end(), e, e + 1, m.group(2) + ("[]" if m.group(3) else ""))
            i = e + 1
        else:
            if not stack:
                return None
            start, name = stack.pop()
            tail = re.match(r"\s*;", code[m.end():])
            out.classes[tuple(n.lower() for _, n in stack) + (name.lower(),)] = (
                start, m.start(), m.end() + (tail.end() if tail else 0), name)
            i = m.end()


def _value(text, p, path):
    v = p.values.get(path)
    return None if v is None else text[v[1]:v[2]].strip()


def _norm(v):
    """Compare values by meaning: True = 1, 25.0 = 25, {""} = {}, quotes and spaces do not matter."""
    if v is None:
        return None
    s = re.sub(r"\s+", "", v).lower()
    if s.startswith("{"):
        s = re.sub(r'""(?=[,}])', "", s)
    s = {"true": "1", "false": "0"}.get(s.strip('"'), s.strip('"'))
    try:
        return repr(float(s))
    except ValueError:
        return s


def _paths(parsed):
    return [k for k in parsed.values if k[0] != _SKIP]


def _cut(text, start, end):
    """Remove text[start:end]; drop the whole line when nothing but a comment is left on it."""
    a = text.rfind("\n", 0, start) + 1
    b = text.find("\n", end)
    b = len(text) if b < 0 else b
    if not text[a:start].strip() and not blank(text[end:b]).strip():
        return text[:a] + text[min(b + 1, len(text)):]
    return text[:start] + text[end:]


def _put(text, path, name, value, class_names):
    """Set one value, adding the setting (and its classes) when the text does not have it."""
    p = parse(text)
    if p is None:
        return text
    v = p.values.get(path)
    if v:
        return text[:v[1]] + " " + value + text[v[2]:]
    tabs = "\t" * (len(path) - 1)
    line = f"{tabs}{name} = {value};\n"
    if len(path) == 1:
        first = p.classes.get((_SKIP,))
        if first:  # keep new settings above the mission list
            return text[:first[0]] + line + "\n" + text[first[0]:]
        return text.rstrip() + "\n" + line
    for depth in range(1, len(path)):
        if path[:depth] not in p.classes:
            t = "\t" * (depth - 1)
            block = f"{t}class {class_names[path[:depth]]}\n{t}{{\n{t}}};\n"
            if depth == 1:
                text = text.rstrip() + "\n\n" + block
            else:
                at = text.rfind("\n", 0, p.classes[path[:depth - 1]][1]) + 1
                text = text[:at] + block + text[at:]
            return _put(text, path, name, value, class_names)
    close = p.classes[path[:-1]][1]
    at = text.rfind("\n", 0, close) + 1
    if text[at:close].strip():  # "class X { a = 1; };" on one line
        return text[:close] + f" {name} = {value}; " + text[close:]
    return text[:at] + line + text[at:]


def _apply(text, new_text, new, paths):
    names = {k: v[3] for k, v in new.classes.items()}
    for path in paths:
        text = _put(text, path, new.values[path][4], _value(new_text, new, path), names)
    return text


def carry(text, old_gen, new_gen):
    """Return text with every setting that differs between two form-generated texts changed the same way."""
    if old_gen == new_gen:
        return text
    old, new = parse(old_gen), parse(new_gen)
    if old is None or new is None or parse(text) is None:
        return text
    changed = [k for k in _paths(new) if _value(new_gen, new, k) != _value(old_gen, old, k)]
    text = _apply(text, new_gen, new, changed)
    for path in [k for k in old.classes if k[0] != _SKIP and k not in new.classes]:
        c = parse(text).classes.get(path)
        if c:
            text = _cut(text, c[0], c[2])
    for path in [k for k in _paths(old) if k not in new.values]:
        v = parse(text).values.get(path)
        if v:
            text = _cut(text, v[0], v[3])
    return text


def differences(text, gen):
    """Settings the form shows differently from the text the server really uses."""
    t, g = parse(text), parse(gen)
    if t is None or g is None:
        return []
    out = []
    for path in _paths(g):
        used, form = _value(text, t, path), _value(gen, g, path)
        if used is None or _norm(used) == _norm(form) or path in _COSMETIC:
            continue
        if path == ("votethreshold",) and _norm(_value(text, t, ("allowedvotecmds",))) == _norm(_value(gen, g, ("allowedvotecmds",))) == "{}":
            continue  # voting is off in both
        secret = "password" in path[-1]
        out.append({"key": "/".join(path), "name": g.values[path][4],
                    "used": "••••" if secret else used[:200], "form": "••••" if secret else form[:200]})
    return out


_COSMETIC = {("resolution_w",), ("resolution_h",), ("resolution_bpp",), ("windowed",), ("adapter",), ("3d_performance",)}


def take_form(text, gen, key):
    """Use the form's value for one setting listed by differences()."""
    g, path = parse(gen), tuple(key.lower().split("/"))
    if g is None or path not in g.values or path[0] == _SKIP:
        raise ValueError("ไม่พบค่านี้ในฟอร์ม")
    if parse(text) is None:
        raise ValueError("ข้อความ manual edit มีวงเล็บ { } ไม่ครบ แก้ข้อความก่อน")
    return _apply(text, gen, g, [path])
