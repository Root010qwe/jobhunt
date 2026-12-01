"""Проверка резюме по открытому словарю терминов и подтверждённым числам."""
import html
import re
from copy import deepcopy

from . import db, resume_model as rm

FORBIDDEN = (
    "перехожу в продакт", "хочу попробовать", "изучаю", "не было опыта",
    "буду рад обсудить, чем могу быть полезен", "роль привлекла тем",
    "в современном мире", "нацелен на результат", "стрессоустойчив",
)
# Numeric canon is supplied from the current candidate, never from repository defaults.
CANON = {}

_TERMS = {
    "Agile": (), "Scrum": ("скрам",), "Kanban": ("канбан",), "Waterfall": (),
    "Jira": (), "Confluence": (), "MS Project": ("Microsoft Project",), "Asana": (),
    "Trello": (), "Figma": (), "Miro": (), "Notion": (), "Excel": (), "Google Sheets": (),
    "SQL": (), "Python": (), "Git": (), "PostgreSQL": ("Postgres",), "ClickHouse": (),
    "Kafka": (), "RabbitMQ": (), "API": (), "REST": (), "SOAP": (), "JSON": (),
    "1С": ("1C",), "BI": (), "Power BI": (), "Tableau": (), "DataLens": (), "ETL": (),
    "LLM": ("большие языковые модели",), "RAG": (), "n8n": (), "RPA": (),
    "AI": ("ИИ", "искусственный интеллект"), "ML": ("машинное обучение",),
    "IoT": ("интернет вещей",), "Wi-Fi": ("WiFi",), "B2B": (), "B2C": (), "SaaS": (),
    "FWA": (), "LTE": (), "GSM": (), "IP/MPLS": (), "3G": (), "5G": (),
    "MVP": (), "CJM": ("customer journey map",), "CustDev": ("customer development",),
    "JTBD": ("jobs to be done",), "A/B-тесты": ("AB-тестирование", "A/B-тестирование"),
    "unit-экономика": ("юнит-экономика", "unit economics"),
    "retention": ("удержание пользователей",), "конверсия": (),
    "воронка": (), "когортный анализ": (), "NPS": (), "LTV": (), "CAC": (),
    "OKR": (), "KPI": (), "roadmap": ("дорожная карта",), "бэклог": ("backlog",),
    "спринты": (), "приоритизация": (), "управление рисками": (),
    "документооборот": (), "управление проектами": ("project management",),
    "продуктовая аналитика": (), "приёмочное тестирование": ("UAT",),
    "критерии приёмки": ("acceptance criteria",), "user stories": ("пользовательские истории",),
    "use cases": ("сценарии использования",), "интеграции": (), "требования": (),
    "техническое задание": ("ТЗ",), "CI/CD": (), "DevOps": (), "PMBOK": (), "BPMN": (),
    "product discovery": (), "продуктовые метрики": (), "MLflow": (), "Docker": (),
    "агентные сервисы": ("AI-агенты", "ИИ-агенты"), "метрики качества": (),
    "промпт-инжиниринг": ("промпты", "промты"), "обратная связь": (),
    "онбординг": (), "письменная речь": (), "внутренние коммуникации": (),
    "организация мероприятий": (), "управление портфелем": (),
    "английский язык": ("английский", "English"),
}
_WORD = re.compile(r"[a-zа-я0-9]+\+*", re.I)
_RUSSIAN = re.compile(r"[а-я]+")
_ENDING = re.compile(
    r"(?:иями|ями|ами|остью|остей|ого|его|ому|ему|ыми|ими|ую|юю|ая|яя|ое|ее|ые|ие|"
    r"ией|иях|иям|ия|ий|ии|ах|ях|ам|ям|ов|ев|ом|ем|ой|ей|ть|а|я|у|ю|ы|и|е|о)$"
)
_REQUIREMENTS = (
    r"требования(?:\s+к\s+кандидату)?|ожидания(?:\s+от\s+кандидата)?|будет\s+плюсом|"
    r"будет\s+преимуществом|наш[ии]\s+ожидания|что\s+мы\s+ожидаем|"
    r"мы\s+ожидаем|что\s+мы\s+жд[её]м(?:\s+от\s+вас)?|что\s+важно|"
    r"пожелания\s+к\s+кандидату"
)
_OTHER_HEADING = (
    r"условия(?:\s+работы)?|мы\s+предлагаем|что\s+(?:мы\s+)?предлагаем|"
    r"задачи|обязанности|что\s+предстоит\s+делать|чем\s+предстоит\s+заниматься|"
    r"о\s+компании|о\s+нас|почему\s+мы|ключевые\s+навыки"
)
_HEADING = re.compile(rf"^\s*(?:(?P<requirements>{_REQUIREMENTS})|{_OTHER_HEADING})\s*(?::\s*|$)", re.I)
_NGRAM_PREFIX = re.compile(
    r"^(?:(?:релевантный\s+|практический\s+|подтвержд[её]нный\s+)?опыт(?:\s+работы)?|"
    r"(?:уверенное\s+|хорошее\s+|базовое\s+)?знание|навыки?|понимание|"
    r"умение|владение|способность|приветствуется|будет плюсом)(?:\s+(?:в|с|по|на))?\s+",
    re.I,
)
_NGRAM_BREAK = re.compile(r"[,;():–—]|\.\s+|\s+и\s+")
_STOP = {
    "а", "в", "и", "или", "к", "на", "от", "по", "с", "со", "для", "у",
    "мы", "вы", "вас", "наш", "это", "также", "как", "который", "год", "лет",
    "опыт", "работа", "команда", "продукт", "проект", "знание", "уровень",
    "навык", "умение", "понимание", "будет", "плюс", "сфера", "область",
    "способность", "хороший", "отличный", "необходимый", "любой",
    "деталь", "единый", "формат", "новый", "инструмент", "нет", "не", "вопрос", "решение",
}
_DOMAIN_WORD_END = re.compile(r"(?:ци[яиюей]|ни[еяйию]|тельн\w*|ств\w*|ическ\w*|инг\w*|метрик\w*|продукт\w*|данн\w*)$")
_VERB_END = re.compile(r"(?:ть|ете|ите|ешь|ется|ются|ывая|ивая)$")
_POSITION = re.compile(
    r"\b(?:(?:проджект|продакт|проектн\w*|продуктов\w*)[\s‑–-]+менеджер\w*|"
    r"(?:менеджер|руководител\w*|администратор)[\s-]+(?:it[\s-]+)?(?:проект|продукт)\w*|"
    r"(?:project|product|program|delivery)\s+manager|scrum[\s-]+master|"
    r"product\s+owner|(?:[\w]+[\s-]+)?(?:аналитик|разработчик|инженер|дизайнер)\w*)\b",
    re.I,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-zа-я]{2,}", re.I)
_PHONE = re.compile(r"(?<!\w)(?:\+?\d[ .()‑-]*){9,14}\d(?!\w)")
_LENGTH_LIMIT = 3300


def _fold(text):
    return text.casefold().replace("ё", "е")


def _stem(word):
    if len(word) >= 5 and _RUSSIAN.fullmatch(word):
        stem = _ENDING.sub("", word)
        if len(stem) >= 3:
            return stem
    return word


def _tokens(text):
    folded = _fold(text)
    # Нормализуем похожие символы в названии 1С и в A/B.
    folded = re.sub(r"\b1c\b", "1с", folded)
    folded = re.sub(r"\b(?:ab|а\s*/\s*в|a\s*/\s*b|а\s*/\s*b)\b", "a/b", folded)
    return tuple(_stem(word) for word in _WORD.findall(folded))


def _contains(haystack, needle):
    return bool(needle and any(haystack[i:i + len(needle)] == needle for i in range(len(haystack))))


def _vacancy_plain(text):
    text = re.sub(r"<(?:br\b[^>]*|/?(?:p|li|div|h[1-6]|ul|ol)\b[^>]*)>", "\n", text, flags=re.I)
    return html.unescape(re.sub(r"</?[a-z][^>]*>", "", text, flags=re.I))


def _requirements(text):
    active = False
    for line in text.splitlines():
        line = line.strip(" \t#*•-–—")
        heading = _HEADING.match(line)
        if heading:
            active = heading.group("requirements") is not None
            line = line[heading.end():]
        if active and line:
            yield line


def _ngrams(text, known):
    """Берёт короткие фразы из строк требований, исключая дубли словаря."""
    stop = {_stem(word) for word in _STOP}
    candidates = {}
    for line in _requirements(text):
        for clause in _NGRAM_BREAK.split(line):
            clause = _NGRAM_PREFIX.sub("", clause.strip().rstrip("."))
            words = _WORD.findall(clause)
            tokens = _tokens(clause)
            if not 2 <= len(tokens) <= 8 or len(tokens) != len(words):
                continue
            for size in (3, 2):
                for i in range(len(tokens) - size + 1):
                    gram = tokens[i:i + size]
                    span = words[i:i + size]
                    if (gram[0] in stop or gram[-1] in stop or any(t.isdigit() or len(t) == 1 for t in gram)
                            or any(_contains(gram, term) or _contains(term, gram) for term in known)
                            or any(_VERB_END.search(_fold(word)) for word in span)
                            or not any(_DOMAIN_WORD_END.search(_fold(word)) for word in span)):
                        continue
                    label = " ".join(span)
                    candidates.setdefault(gram, label)
    chosen = {}
    for gram, label in candidates.items():
        if not any(set(other).intersection(gram) for other in chosen):
            chosen[gram] = label
        if len(chosen) == 10:
            break
    return chosen


def _keywords(vacancy_text, key_skills):
    text = _vacancy_plain(vacancy_text)
    vacancy_tokens = _tokens(text)
    aliases = {
        label: tuple(_tokens(option) for option in (label, *alternatives))
        for label, alternatives in _TERMS.items()
    }
    terms, seen = {}, set()
    for label in key_skills or []:
        if not isinstance(label, str):
            continue
        label = label.strip()
        gram = _tokens(label)
        variants = next((options for options in aliases.values() if gram in options), (gram,))
        if gram and not seen.intersection(variants):
            terms[label] = variants
            seen.update(variants)
    for label, variants in aliases.items():
        if not seen.intersection(variants) and any(_contains(vacancy_tokens, gram) for gram in variants):
            if label == "BI" and any(_contains(vacancy_tokens, gram) for gram in aliases["Power BI"]):
                continue
            terms[label] = variants
            seen.update(variants)
    for gram, label in _ngrams(text, seen).items():
        terms[label] = (gram,)
    return terms


def _coverage(resume_text, vacancy_text, key_skills):
    terms = _keywords(vacancy_text, key_skills)
    resume_tokens = _tokens(resume_text)
    found, omitted = [], {}
    for label, variants in terms.items():
        if any(_contains(resume_tokens, gram) for gram in variants):
            found.append(label)
        else:
            omitted[label] = variants

    sources = []
    if omitted:
        master = db.kv_get("master_resume") or {}
        if master:
            sources.append(_tokens(rm.plain_text(master)))
        sources.extend(_tokens(fact) for fact in db.kv_get("facts", []) or [] if isinstance(fact, str))
    missing = [
        {"keyword": label, "status": "можно добавить честно" if any(
            _contains(source, gram) for source in sources for gram in variants
        ) else "пробел"}
        for label, variants in omitted.items()
    ]
    percent = round(100 * len(found) / len(terms)) if terms else 100
    return {"percent": percent, "found": found, "missing": missing}


def _issue(kind, severity, message, fix):
    return {"kind": kind, "severity": severity, "message": message, "fix": fix}


def _structure(resume, text):
    for job in resume["experience"]:
        company = job.get("company") or ""
        label = company or "место работы без названия"
        if not company.strip():
            yield _issue("structure", "high", "В опыте не указана компания.", "Укажите название компании.")
        if not (job.get("period") or "").strip():
            yield _issue("structure", "high", f"Не указан период работы: {label}.", "Добавьте даты начала и окончания.")
        if not (job.get("position") or "").strip():
            if _POSITION.search(job.get("subtitle") or ""):
                yield _issue("structure", "mid", f"Должность не вынесена отдельной строкой: {label}.",
                             "Вынесите должность в поле position.")
            else:
                yield _issue("structure", "high", f"Должность не распознана: {label}.",
                             "Укажите должность в поле position.")
    contacts = " ".join(resume["contacts"])
    for caption, pattern in (("email", _EMAIL), ("телефон", _PHONE)):
        if not pattern.search(contacts):
            yield _issue("structure", "high", f"В шапке отсутствует {caption}.", "Добавьте контакт в шапку резюме.")

    # Стандартные заголовки выводятся render только при наличии секций.
    for key, label in (("experience", "Опыт работы"), ("education", "Образование"), ("skills", "Навыки")):
        if not resume[key]:
            yield _issue("structure", "mid", f"Отсутствует раздел «{label}».", "Заполните раздел в структуре резюме.")
    if len(text) > _LENGTH_LIMIT:
        yield _issue("structure", "low", f"Резюме длиннее ориентира для одной страницы: {len(text)} знаков.",
                     f"Сократите менее релевантные пункты примерно до {_LENGTH_LIMIT} знаков.")


def _phrases(text, label, forbidden):
    # Разрешаем отличия в пробелах/знаках препинания, но не матчим внутри другого слова.
    normalized = " ".join(_WORD.findall(_fold(text)))
    for phrase in forbidden:
        key = " ".join(_WORD.findall(_fold(phrase)))
        if not key:
            continue
        end = r"\w*" if key == "стрессоустойчив" else r"(?!\w)"
        if re.search(rf"(?<!\w){re.escape(key)}{end}", normalized):
            yield _issue("phrases", "mid", f"{label}: запрещённая фраза «{phrase}».",
                         "Уберите фразу или замените подтверждённым фактом.")


_NUM = r"(?<![\w+])(?P<number>\d+(?:[ \u00a0\u202f]\d{3})*(?:[.,]\d+)?)(?P<plus>\+)?(?![\w+])"
_NUMBER_VALUE = re.compile(_NUM)
_APPROX = r"(?:[~≈]\s*|(?:около|примерно|порядка|более|свыше)\s+)?"
_METRICS = {
    "релизы": r"релиз\w*",
    "интеграции": r"интеграц\w*",
    "клиенты": r"клиент\w*",
    "устройства": r"устройств\w*",
    "пользователи": r"пользовател\w*",
    "собеседования": r"собеседован\w*",
    "сотрудники": r"сотрудник\w*",
    "своя команда": r"(?:сво[яейю]|собственн\w*)\s+команд\w*",
    "участники": r"участник\w*",
    "организации": r"организаци\w*",
}
_MONTHS = r"(?:месяц\w*|мес\.?(?!\w))"
_WEEKS = r"(?:недел\w*|нед\.?(?!\w))"
_MILLIONS = r"(?:млн\.?|миллион\w*)"
# Предпочитаем единицы измерения и явную связь числа с показателем.
_SPECIAL_METRICS = {
    "MVP": (
        rf"\bmvp\b[^0-9.,;:\n]{{0,32}}?(?:\bза\s+|[:–—-]\s*|\s+){_APPROX}{_NUM}\s*{_MONTHS}",
        rf"{_APPROX}{_NUM}\s*{_MONTHS}\s+до\s+mvp\b",
    ),
    "найм": (rf"\b(?:найм\w*|нанял\w*|подобрал\w*|закрыл\s+ваканси\w*)\b[^0-9.,;:\n]{{0,65}}?(?:\bза\s+|[:–—-]\s*|\s+){_APPROX}{_NUM}\s*{_WEEKS}",),
    "бюджет": (rf"\b(?:бюджет\w*|проект\w*\s+на)\s*(?:[:=–—-]\s*|в\s+размере\s+)?{_APPROX}{_NUM}\s*{_MILLIONS}",),
}


def _number_value(match, text):
    value = re.sub(r"\s", "", match["number"]).replace(",", ".")
    prefix = text[max(0, match.start("number") - 12):match.start("number")]
    return value + ("+" if match["plus"] or re.search(r"(?:более|свыше)\s+$", prefix) else "")


def _metric_matches(text, key):
    key = "MVP" if _fold(key) == "mvp" else _fold(key)
    if key in _SPECIAL_METRICS:
        for pattern in _SPECIAL_METRICS[key]:
            yield from re.finditer(pattern, text)
        return

    alias = _METRICS.get(key, re.escape(key))
    metric = rf"\b(?:{alias})\b"
    # Не связываем «участники из 6 организаций» и «устройство на 25 статусов»
    # с числом участников или устройств.
    before = rf"{_APPROX}{_NUM}\s+(?:[а-я]+(?:ых|их|ые|ие)\s+){{0,2}}{metric}"
    separator = r"\s*[:=–—-]\s*"
    if key == "своя команда":
        separator = rf"(?:{separator}|\s+(?:из\s+)?)"
    after = rf"{metric}{separator}{_APPROX}{_NUM}"
    yield from re.finditer(before, text)
    yield from re.finditer(after, text)
    if key != "своя команда":
        yield from re.finditer(rf"{metric}\s+{_APPROX}{_NUM}(?=[ \t]*(?:[.,;:)\n]|$))", text)


def _numbers(text, label, canon):
    text = _fold(text).replace("**", "")
    for key, expected in canon.items():
        expected = str(expected)
        target = _NUMBER_VALUE.search(expected)
        if not target:
            continue
        valid = _number_value(target, expected)
        seen = set()
        for match in _metric_matches(text, key):
            actual = _number_value(match, text)
            if actual != valid and actual not in seen:
                seen.add(actual)
                yield _issue("numbers", "high", f"{label}: «{key}» — найдено {actual}, ожидалось {expected}.",
                             f"Сверьтесь с источником и укажите подтверждённое значение: {expected}.")


def check(resume: dict, vacancy_text: str, key_skills: list[str] | None = None,
          letter: str = "", forbidden: list[str] | None = None, canon: dict | None = None) -> dict:
    """Возвращает оценку покрытия и список проверяемых проблем."""
    resume = rm.normalize(deepcopy(resume))
    text = rm.plain_text(resume)
    coverage = _coverage(text, vacancy_text, key_skills)
    issues = list(_structure(resume, text))
    phrases = dict.fromkeys((*FORBIDDEN, *(forbidden or [])))
    canon = CANON if canon is None else canon
    for label, content in (("Резюме", text), ("Письмо", letter)):
        issues.extend(_phrases(content, label, phrases))
        issues.extend(_numbers(content, label, canon))

    weights = {"high": 12, "mid": 5, "low": 2}
    score = max(0, round(65 + 0.35 * coverage["percent"]) - sum(weights[i["severity"]] for i in issues))
    summary = f"Проверка резюме: {score}/100"
    if coverage["missing"]:
        missing = ", ".join(f'«{item["keyword"]}»' for item in coverage["missing"][:3])
        summary += f": нет {missing}"
    elif issues:
        summary += f": замечаний — {len(issues)}"
    return {"score": score, "coverage": coverage, "issues": issues, "summary": summary,
            "disclaimer": "Локальная проверка структуры и терминов; не прогноз решения ATS работодателя."}
