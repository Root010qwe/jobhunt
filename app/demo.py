"""Демо-данные с вымышленным кандидатом: ./run.sh --demo  (база в папке demo-data/)."""
import asyncio
import json
from datetime import date, timedelta

from . import db, resume_model as rm, resumes

PROFILE = {
    "last_name": "Петрова", "first_name": "Анна", "middle_name": "Сергеевна",
    "email": "anna.petrova@example.com", "phone": "+7 900 000-00-00", "telegram": "@anna_pm_demo",
    "city": "Москва", "relocation": "Не планирую", "birth_date": "", "citizenship": "Россия",
    "university": "НИУ «Пример», прикладная информатика (2021–2025)", "position": "Junior Product Manager",
    "salary": "от 120 000 ₽", "hh_url": "", "linkedin": "", "github": "", "portfolio": "", "english": "B2",
    "cover_template": (
        "Здравствуйте!\n\nОткликаюсь на вакансию «{role}» в {company}. Я начинающий продакт-менеджер "
        "с опытом аналитика: умею считать воронки, формулировать гипотезы и доводить их до A/B-теста.\n\n"
        "На стажировке запустила онбординг, который поднял конверсию в первую покупку на 12 %, "
        "и собрала дашборд retention, которым пользуется вся команда.\n\n"
        "Буду рада обсудить, чем могу быть полезна.\n\n{name}"
    ),
}

RESUME_HTML = """<h1>Петрова Анна Сергеевна</h1>
<div class="contacts">Москва • anna.petrova@example.com • +7 900 000-00-00 • Tg: @anna_pm_demo</div>
<div class="headline">Junior Product Manager · продуктовая аналитика, эксперименты, AI-инструменты</div>
<h2>О себе</h2><p>Начинающий продакт-менеджер с бэкграундом продуктового аналитика. Считаю воронки, формулирую гипотезы и довожу их до A/B-тестов.</p>
<h2>Опыт работы</h2>
<div class="job"><div class="job-head"><b>ООО «Пример Маркет»</b><span>2024 – наст. время</span></div><div class="job-role">Стажёр продакт-менеджера</div>
<ul><li>Запустила новый онбординг: +12 % конверсии в первую покупку.</li><li>Собрала дашборд retention в SQL и Metabase.</li><li>Провела 15 интервью с пользователями, сформировала бэклог гипотез.</li></ul></div>
<h2>Образование</h2><p><b>НИУ «Пример»</b>, прикладная информатика, 2021–2025</p>
<h2>Навыки</h2><ul><li>SQL, Python (pandas), A/B-тесты, Amplitude, Figma, Jira</li><li>Английский — B2</li></ul>"""

APPS = [  # дней назад, компания, вакансия, тип, статус, следующий шаг, через сколько дней
    (1, "Яндекс", "Стажёр-менеджер продукта в Яндекс Маркет", "Стажировка", "ready", "", None),
    (2, "Авито", "Junior продакт-менеджер (Авито Работа)", "Работа", "ready", "", None),
    (3, "Т-Банк", "Младший продакт-менеджер B2C", "Работа", "screening", "Созвон с HR", 1),
    (5, "VK", "Менеджер продукта (ИИ-ассистенты)", "Работа", "interview", "Продуктовое интервью", 2),
    (6, "X5 Tech", "Product Analyst (AI-first)", "Работа", "test", "Сдать тестовое", 0),
    (8, "МТС", "Стажёр аналитик данных", "Стажировка", "applied", "", None),
    (9, "2ГИС", "Менеджер B2B-проектов", "Работа", "waiting", "Написать рекрутеру", -1),
    (11, "Ozon", "Младший менеджер продукта", "Работа", "applied", "", None),
    (13, "МегаФон", "Стажёр по ИИ и аналитическим продуктам", "Стажировка", "rejected", "", None),
    (15, "Kaspersky", "Junior Product Manager", "Работа", "offer", "Ответить на оффер", 3),
    (17, "Lamoda", "Менеджер продукта (лояльность)", "Работа", "rejected", "", None),
    (20, "Winline", "Младший продуктовый аналитик", "Работа", "skipped", "", None),
]

VACANCIES = [  # компания, вакансия, источник, мета, fit, из моего списка, корзина, почему, флаги, сайт компании
    ("Яндекс", "Менеджер продукта ИИ-компаньона", "Яндекс", "Москва · гибрид · 1–3 года", 92, 1, "fit",
     "Целевая роль в AI-продукте: гипотезы, A/B и метрики удержания — ровно ваш опыт со стажировки.", [], 1),
    ("Авито", "Продакт-менеджер команды Авито Соседи", "Авито", "Москва · 1–3 года", 88, 1, "fit",
     "B2C-маркетплейс, эксперименты и интервью с пользователями — сильное совпадение.", [], 1),
    ("Т-Банк", "Младший продакт-менеджер (ИИ-ассистенты)", "Т-Банк", "Москва · без опыта", 86, 1, "fit",
     "Junior-позиция в финтехе, LLM-продукт, ждут аналитический бэкграунд.", [], 1),
    ("VK", "Менеджер продукта B2B ИИ-агенты", "VK", "Москва · гибрид", 81, 1, "fit",
     "Продукт на LLM, B2B; грейд на грани — просят 1–2 года.", ["опыт от 1 года"], 1),
    ("Ozon", "Junior Product Manager — поиск", "hh.ru", "Москва · 1–3 года", 78, 0, "fit",
     "Продукт с метриками и A/B, большая аудитория.", [], 0),
    ("Playrix", "Junior Project Manager", "Playrix", "удалённо", 74, 1, "fit",
     "IT-проекты в геймдеве, удалёнка подходит.", ["геймдев"], 1),
    ("Okkam", "Стажёр — менеджер проектов (IT, B2B)", "hh.ru", "без опыта · Москва", 71, 0, "fit",
     "Стажировка в IT-проектах, старт без опыта.", ["стажировка"], 0),
    ("Crezu", "Junior+ Product Manager — эксперименты и монетизация", "hh.ru", "1–3 года · удалённо", 64, 0, "maybe",
     "Продукт и эксперименты, но домен — микрокредиты.", ["финансовые микрозаймы"], 0),
    ("МТС", "Продуктовый аналитик [МТС Web Services]", "МТС", "Москва", 58, 1, "maybe",
     "Аналитика продукта — роль из «возможно».", [], 1),
    ("Higgsfield", "Product Manager (Product Growth)", "Higgsfield", "Алматы / удалённо", 55, 1, "maybe",
     "Growth-продукт, но требуют 3+ года.", ["опыт от 3 лет"], 1),
    ("Пример Строй", "Менеджер продукта (стройматериалы)", "hh.ru", "Москва", 18, 0, "no",
     "«Продукт» в смысле товара — не IT.", ["не IT-домен"], 0),
    ("Пример Банк", "Senior Product Owner", "hh.ru", "Москва · 6+ лет", 22, 0, "no",
     "Senior, обязательный опыт от 6 лет.", ["senior"], 0),
]


MASTER = {
    "name": "Петрова Анна Сергеевна",
    "headline": "Junior Product Manager · продуктовая аналитика, эксперименты, AI-инструменты",
    "contacts": ["Москва", "anna.petrova@example.com", "+7 900 000-00-00", "Telegram @anna_pm_demo"],
    "about": "Начинающий продакт-менеджер с бэкграундом продуктового аналитика. Считаю воронки, формулирую гипотезы и довожу их до A/B-тестов; собираю дашборды, которыми пользуется команда.",
    "experience": [
        {"company": "ООО «Пример Маркет»", "location": "Москва", "period": "2024 – наст. время", "role": "Стажёр продакт-менеджера",
         "context": "Маркетплейс товаров для дома, 2 млн покупателей в месяц.",
         "projects": [{"name": "Онбординг новых покупателей", "bullets": ["Запустила новый онбординг: +12 % конверсии в первую покупку за 6 недель.", "Провела 15 интервью с пользователями и собрала бэклог из 30 гипотез."]},
                      {"name": "Аналитика удержания", "bullets": ["Собрала дашборд retention в SQL и Metabase; им пользуется вся продуктовая команда.", "Нашла сегмент с оттоком 40 % на второй неделе, предложила и проверила 3 гипотезы."]}]},
    ],
    "education": [{"org": "НИУ «Пример»", "period": "2021 – 2025", "degree": "Бакалавр, прикладная информатика"}],
    "skills": [{"group": "Продукт", "items": "CustDev, гипотезы, A/B-тесты, бэклог и приоритизация, роадмап"},
               {"group": "Данные", "items": "SQL, Python (pandas), Amplitude, Metabase"},
               {"group": "Инструменты", "items": "Figma, Jira, Notion"}, {"group": "Языки", "items": "русский — родной, английский — B2"}],
    "extra": ["Финалистка кейс-чемпионата по продуктовой аналитике (2024)."],
    "interests": "настольные игры, бег, фотография",
}

DRAFT = {
    "resume": {**MASTER, "headline": "Менеджер продукта · AI-ассистенты, эксперименты, продуктовая аналитика",
               "about": "Продакт с аналитическим бэкграундом: запускаю фичи от интервью до A/B-теста и считаю, что они дали. Для AI-ассистента сильна в гипотезах о сценариях использования и метриках качества ответов."},
    "letter": "Здравствуйте! Откликаюсь на роль менеджера продукта ИИ-компаньона: хочу работать над продуктом, где ценность измеряется тем, вернётся ли человек завтра.\n\nНа стажировке я запустила онбординг, который поднял конверсию в первую покупку на 12 %, и собрала дашборд удержания, по которому команда принимает решения. Сценарии ИИ-компаньона хочу развивать так же: от интервью до эксперимента.\n\nБуду рада обсудить задачи команды.\nАнна Петрова, +7 900 000-00-00",
    "letter_short": "Здравствуйте! Продакт с аналитическим бэкграундом: онбординг +12 % к конверсии, дашборд удержания для команды. Хочу развивать ИИ-компаньона от гипотез до экспериментов. Анна Петрова, +7 900 000-00-00",
    "match": [{"req": "Опыт запуска продуктовых фич", "evidence": "Онбординг: +12 % конверсии за 6 недель", "level": "strong"},
              {"req": "Работа с метриками и экспериментами", "evidence": "A/B-тесты, дашборд retention в SQL и Metabase", "level": "strong"},
              {"req": "Исследования пользователей", "evidence": "15 интервью, бэклог из 30 гипотез", "level": "strong"},
              {"req": "Понимание LLM-продуктов", "evidence": "Пользуется AI-инструментами, коммерческого опыта с LLM нет", "level": "partial"},
              {"req": "Опыт B2C-продукта от 1 года", "evidence": "Стажировка в маркетплейсе — меньше года", "level": "partial"}],
    "changes": "Заголовок и «О себе» — под AI-ассистента; на первом месте эксперименты и метрики удержания",
}


VACANCY_TEXT = """Менеджер продукта ИИ-компаньона
Чем предстоит заниматься
Развивать сценарии использования ИИ-компаньона в подписке
Формулировать гипотезы и проверять их в A/B-экспериментах
Работать с метриками удержания и качества ответов
Проводить исследования с пользователями
Мы ждём
Опыт запуска продуктовых фич от 1 года
Умение работать с данными: SQL, продуктовые метрики
Интерес к LLM-продуктам
Мы предлагаем
Гибридный формат, сильную команду, ДМС с первого дня"""


DESCRIPTIONS = {
    "Продакт-менеджер команды Авито Соседи": """Продакт-менеджер команды Авито Соседи
Чем предстоит заниматься
Развивать сервис объявлений между соседями: от исследований до запуска
Формулировать гипотезы, проверять их в A/B-тестах и считать эффект
Работать с дизайнером, аналитиком и командой разработки
Мы ждём
Опыт в продукте или продуктовой аналитике от 1 года
SQL и понимание продуктовых метрик
Умение говорить с пользователями""",
    "Младший продакт-менеджер (ИИ-ассистенты)": """Младший продакт-менеджер (ИИ-ассистенты)
Задачи
Запускать сценарии ИИ-ассистента в мобильном банке
Следить за качеством ответов модели и метриками удовлетворённости
Собирать обратную связь и приоритизировать бэклог
Требования
Аналитический склад ума, SQL
Интерес к LLM и умение формулировать требования к ним""",
}

FACTS = [  # тема, заголовок, текст, цифры, теги, статус, заметка
    ("experience", "Онбординг: +12 % к конверсии", "Перезапустила онбординг новых покупателей: +12 % конверсии в первую покупку за 6 недель.",
     ["+12 %", "6 недель"], ["онбординг", "A/B-тесты", "B2C", "конверсия"], "confirmed", ""),
    ("experience", "Дашборд удержания", "Собрала дашборд retention в SQL и Metabase — по нему продуктовая команда принимает решения.",
     [], ["SQL", "Metabase", "retention", "метрики"], "confirmed", ""),
    ("project", "Интервью с пользователями", "Провела 15 глубинных интервью и собрала бэклог из 30 гипотез.",
     ["15 интервью", "30 гипотез"], ["CustDev", "интервью", "discovery", "гипотезы"], "confirmed", ""),
    ("achievement", "Кейс-чемпионат по аналитике", "Финалистка кейс-чемпионата по продуктовой аналитике (2024).",
     [], ["кейс-чемпионат", "аналитика"], "confirmed", ""),
    ("skill", "Python для анализа", "Python (pandas) — считаю когорты и чищу данные для дашбордов.",
     [], ["Python", "pandas", "когорты"], "confirmed", ""),
    ("motivation", "Почему продукт", "Хочу отвечать за метрики продукта целиком — от гипотезы до эффекта на большой аудитории.",
     [], ["мотивация"], "confirmed", ""),
    ("skill", "Промпт-инжиниринг", "Пишу промпты и собираю простых LLM-ассистентов для своих задач.",
     [], ["LLM", "AI", "промпты"], "legend", "Готовьтесь показать пример промпта и что он решал."),
    ("experience", "«Руководила командой»", "Не говорить, что руководила командой: на стажировке у меня не было подчинённых.",
     ["руководила командой"], ["команда"], "never", "Правильно: «координировала дизайнера и аналитика по задаче онбординга»."),
    ("project", "Pet-проект: бот для заметок", "Сделала Telegram-бота для заметок.",
     [], ["Telegram", "pet-проект"], "ask", "Сколько пользователей у бота и что он умеет? Есть ли ссылка?"),
]
INBOX = [
    ("skill", "Figma на уровне прототипов", "Собираю кликабельные прототипы в Figma для проверки сценариев с пользователями.",
     ["Figma", "прототипы"]),
    ("experience", "Метрики качества поиска", "Предложила метрику «доля пустых выдач» и снизила её на 8 % с командой поиска.",
     ["поиск", "метрики"]),
]
ATS = {"score": 86, "summary": "Проверка резюме: 86/100: ключевые слова вакансии покрыты, цифры согласованы.",
       "issues": [{"kind": "keyword", "severity": "medium", "message": "Нет слова «LLM» в навыках", "fix": "Добавьте LLM в группу «Продукт»"}],
       "coverage": {"percent": 86, "found": ["A/B-тесты", "SQL", "метрики"], "missing": ["LLM"]}}


def run():
    """Демо пересобирается при каждом запуске, чтобы даты были свежими."""
    if db.DB_PATH.exists() and "demo" in str(db.DATA):
        db.DB_PATH.unlink()
    db.init()
    from . import kb
    kb.init()
    db.kv_set("migrated_v2", {"at": db.now(), "demo": True})
    db.kv_set("profile", PROFILE)
    db.kv_set("auto_crawl", {"enabled": False, "hours": 6})
    db.kv_set("search_profile", {"candidate": "Анна, Москва. Стажёр продакт-менеджера в маркетплейсе: онбординг +12 % к конверсии, "
              "дашборд retention в SQL и Metabase, 15 интервью с пользователями. Бакалавр прикладной информатики, английский B2."})
    db.kv_set("master_resume", rm.normalize(MASTER))
    asyncio.run(resumes.html_to_pdf(RESUME_HTML, "Резюме_Петрова_Анна_общее.pdf"))
    main = db.run("INSERT INTO resumes(name,kind,file,text,html,is_main,created_at) VALUES(?,?,?,?,?,1,?)",
                  ("Общее (RU)", "base", "Резюме_Петрова_Анна_общее.pdf", RESUME_HTML, RESUME_HTML, db.now()))
    today = date.today()
    for ago, co, role, track, st, nxt, due in APPS:
        d = (today - timedelta(days=ago)).isoformat()
        rid, rname = main, "Общее (RU)"
        if st in ("interview", "test", "offer"):
            rname = f"Резюме_Петрова_Анна_{co.replace(' ', '_')}"
            rid = db.run("INSERT INTO resumes(name,kind,file,text,created_at) VALUES(?,?,?,?,?)",
                         (rname, "tailored", "Резюме_Петрова_Анна_общее.pdf", RESUME_HTML, db.now()))
        hist = [{"s": "ready", "at": d}] + ([{"s": "applied", "at": d}] if st != "ready" else []) + \
               ([{"s": st, "at": today.isoformat()}] if st not in ("ready", "applied") else [])
        letter = PROFILE['cover_template'].replace('{company}', co).replace('{role}', role).replace('{name}', 'Анна Петрова')
        db.run("""INSERT INTO applications(company,role,track,status,link,resume,resume_id,cover,cover_text,applied_date,prep_date,next,next_at,history,created_at,updated_at)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (co, role, track, st, "https://example.com/vacancy", rname, rid, 1, letter,
                "" if st == "ready" else d, d, nxt, (today + timedelta(days=due)).isoformat() if due is not None else "",
                json.dumps(hist, ensure_ascii=False), db.now(), db.now()))
    for i, (co, title, src, meta, fit, watch, bucket, why, flags, site) in enumerate(VACANCIES):
        ts = (today - timedelta(days=0 if i < 6 else 1)).isoformat() + "T09:00:00"
        url = f"https://example.com/vacancy/{i}"
        vid = db.run("""INSERT INTO vacancies(source,company,brand,title,url,meta,score,fit,bucket,fit_reason,fit_flags,scored_with,
                        scored_at,watch,state,found_at,last_seen,apply_url,description) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (src, co, co, title, url, meta, fit, fit, bucket, why, json.dumps(flags, ensure_ascii=False), "desc", ts,
                      watch, "new", ts, ts, url if site else "", DESCRIPTIONS.get(title, "")))
        db.run("INSERT INTO postings(vacancy_id,source,url,title,company,is_company_site,found_at,last_seen) VALUES(?,?,?,?,?,?,?,?)",
               (vid, src, url, title, co, site, ts, ts))
    vid = db.one("SELECT id FROM vacancies WHERE title LIKE 'Менеджер продукта ИИ-компаньона%'")["id"]
    db.run("UPDATE vacancies SET description=? WHERE id=?", (VACANCY_TEXT, vid))
    for title, ver in (("Менеджер продукта ИИ-компаньона", 1), ("Продакт-менеджер команды Авито Соседи", 1),
                       ("Младший продакт-менеджер (ИИ-ассистенты)", 1)):
        v = db.one("SELECT id, company FROM vacancies WHERE title=?", (title,))
        letter = DRAFT["letter"].replace("менеджера продукта ИИ-компаньона", "«" + title + "»")
        db.run("""INSERT INTO drafts(vacancy_id,version,resume,letter,letter_short,match,changes,model,ats,kind,created_at)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (v["id"], ver, json.dumps(rm.normalize(DRAFT["resume"]), ensure_ascii=False), letter,
                  DRAFT["letter_short"], json.dumps(DRAFT["match"], ensure_ascii=False), DRAFT["changes"], "sonnet",
                  json.dumps(ATS, ensure_ascii=False), "full", db.now()))
    for t, title, text, nums, tags, st, note in FACTS:
        kb.save_fact({"topic": t, "title": title, "text": text, "short": text[:120], "numbers": nums, "tags": tags,
                      "status": st, "interview_note": note}, "manual", "demo")
    for t, title, text, tags in INBOX:
        kb.save_fact({"topic": t, "title": title, "text": text, "short": text[:120], "tags": tags, "status": "inbox"}, "thread", "demo")
    kb.add_style("Начинать ответ с вывода, 3–4 предложения", "do", "", "thread", "demo", active=0)
    kb.add_answer("Почему вы хотите работать у нас?", "Хочу отвечать за метрики продукта на большой аудитории: на стажировке "
                  "довела онбординг до +12 % к конверсии и хочу масштабировать такой подход.", "Авито", "Анкета на сайте",
                  "thread", "demo", approved=False)
    for task, mdl, tin, tout, cost in (("tailor", "sonnet", 41000, 6200, 0.22), ("analyze", "haiku", 18000, 2100, 0.03),
                                       ("questions", "haiku", 9000, 900, 0.01), ("tailor", "sonnet", 39000, 5800, 0.2)):
        db.run("INSERT INTO ai_usage(at,task,model,input_tokens,output_tokens,cost_usd) VALUES(?,?,?,?,?,?)",
               (db.now(), task, mdl, tin, tout, cost))
    db.run("INSERT INTO runs(started_at,finished_at,found,new,log) VALUES(?,?,?,?,?)",
           (db.now(), db.now(), len(VACANCIES), len(VACANCIES), "demo"))


if __name__ == "__main__":
    run()
    print("demo ok:", db.DATA)
