"""Routing and bounded SQL repair. Only the database creates answer content."""
import re

from .database import QueryError, run
from .llm import ModelError

TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩يكى", "01234567890123456789یکی")
WRITE = re.compile(r"(?:^\s*(?:insert\s+into|delete\s+from|update\s+\w+\s+set|drop\s+table|alter\s+table|create\s+table|attach\s+database|pragma)\b|\b(?:delete|drop|erase|remove)\s+(?:(?:the|all|any|cancelled|canceled|scheduled|finished|some|database)\s+)*(?:matches|rows|tables?|database|data|fixtures|records)\b|\b(?:پاک|حذف|ویرایش|به روز|خالی|تغییر|اضافه)\s*(?:اش)?\s*(?:کن(?:ید)?|بکن(?:ید)?|بده|دهید)\b)")
UNAVAILABLE = re.compile(r"\b(?:fans?|supporters?|attendance|salary|salaries|transfers?|assists?|xg|هوادار(?:ان|ها)?|تماشاگر(?:ان|ها)?|دستمزد|حقوق بازیکن|نقل\s*و\s*انتقالات|پاس گل)\b")
VAGUE_TEAM = re.compile(r"^(?:who is |which is |what is |which team is )?(?:the )?best team(?: in (?:the )?league)?[?.! ]*$|^(?:who is |which is |what is )?(?:the )?best club[?.! ]*$|^(?:بهترین تیم(?: لیگ)? (?:کدام(?: تیم)? است|کیست|کدامه|کدومه)|بهترین تیم(?: لیگ)?)[؟?.! ]*$")
VAGUE_PLAYER = re.compile(r"^(?:who is |which is |what is |which player is )?(?:the )?best player(?: in (?:the )?league)?[?.! ]*$|^بهترین بازیکن(?: لیگ)?(?: (?:کیست|چه کسی است|کدام است|کیه))?[؟?.! ]*$")
STANDARD = re.compile(
    r"(?:^who (?:is|leads) (?:top of the league table|the league table)|صدرنشین.{0,15}(?:لیگ|جدول)|جدول لیگ.{0,40}صدرنشین"
    r"|\btop\s+(?:\d+\s+)?(?:goal\s*)?scorers\b|گلزن.{0,15}برتر|^how many matches have been played|^تا الان چند بازی انجام شده"
    r"|tehran derby|دربی.{0,25}(?:استقلال|تهران)|(?:goalkeeper|دروازه بان).{0,60}(?:clean sheets?|کلین شیت)"
    r"|(?:most|how many|count|بیشترین|چند).{0,45}(?:red cards?|yellow cards?|penalt(?:y|ies)|کارت (?:قرمز|زرد)|پنالتی)"
    r"|\bhome (?:record|points)\b|بهترین تیم میزبان|بیشترین امتیاز خانگی"
    r"|^(?:list|show).{0,25}own goals\b|گل های به خودی را (?:لیست|فهرست) کن"
    r"|(?:changed head coach|سرمربی عوض|most minutes|بیشترین دقیقه|most different starting formations|بیشترین آرایش متفاوت)"
    r"|(?:after the \d+(?:st|nd|rd|th) minute|بعد از دقیقه \d+|var decisions of each kind|var\) چند بار و چه تصمیم))"
)

TEXT = {
    "fa": {
        "refuse_write": "این پایگاه فقط‌خواندنی است؛ هیچ داده‌ای حذف، اضافه یا ویرایش نشد.",
        "refuse_out_of_scope": "این اطلاعات در داده‌های این فصل موجود نیست. نمی‌توانم جواب را حدس بزنم.",
        "team": "بهترین تیم را با چه معیاری می‌خواهی: امتیاز لیگ، گل زده یا عملکرد خانگی؟",
        "player": "بهترین بازیکن را با چه معیاری می‌خواهی: گل زده، کلین‌شیت یا دقایق بازی؟",
        "empty": "هیچ ردیفی برای این سؤال پیدا نشد.",
        "one": "نتیجه بر اساس داده‌های لیگ:", "many": "ردیف اول نتیجه:", "null": "نامشخص",
        "not_configured": "مدل هنوز تنظیم نشده است. برای سؤال‌های آماری، تنظیمات LLM را در README دنبال کن.",
        "authorization": "سرویس مدل دسترسی را نپذیرفت. کلید و مجوز مدل را بررسی کن.",
        "endpoint_or_model": "سرویس یا نام مدل پیدا نشد. آدرس پایه و شناسهٔ مدل را بررسی کن.",
        "quota": "سرویس مدل محدودیت مصرف یا اعتبار اعلام کرده است.",
        "provider_configuration": "سرویس قالب درخواست را نپذیرفت. شناسهٔ مدل و پشتیبانی JSON را بررسی کن.",
        "provider_unavailable": "ارتباط با سرویس مدل برقرار نشد یا زمان آن تمام شد.",
        "invalid_model_output": "مدل نتوانست خروجی معتبر تولید کند؛ هیچ جواب حدسی نمایش داده نشد.",
        "query_failed": "SQL معتبر و قابل‌اجرا به دست نیامد. مراحل بررسی را در تریس ببین.",
    },
    "en": {
        "refuse_write": "This database is read-only. No data was changed.",
        "refuse_out_of_scope": "That information is not available in this snapshot. I won't guess.",
        "team": "How should I measure the best team: league points, goals scored, or home record?",
        "player": "How should I measure the best player: goals scored, clean sheets, or minutes played?",
        "empty": "No rows match this question.",
        "one": "From the league data:", "many": "First row of the result:", "null": "not recorded",
        "not_configured": "No language model is configured. See README for setup before asking data questions.",
        "authorization": "The model provider denied access. Check the API key and model permission.",
        "endpoint_or_model": "The model or endpoint was not found. Check the base URL and model ID.",
        "quota": "The model provider reported a quota or rate limit.",
        "provider_configuration": "The provider rejected the request format. Check the model and JSON mode settings.",
        "provider_unavailable": "The model service is unavailable or timed out.",
        "invalid_model_output": "The model did not produce a valid response. No guessed answer was returned.",
        "query_failed": "No valid executable SQL was produced. Open the trace for details.",
    },
}
SUGGESTIONS = {
    "team": {"fa": ["صدرنشین جدول لیگ از نظر امتیاز کدام تیم است؟", "کدام تیم بیشترین گل زده را دارد؟", "کدام تیم بیشترین امتیاز خانگی را دارد؟"], "en": ["Who leads the standings by points?", "Which team has scored the most goals?", "Which team has the most home points?"]},
    "player": {"fa": ["۵ گلزن برتر لیگ با نام تیمشان چه کسانی هستند؟", "کدام دروازه‌بان بیشترین کلین‌شیت را دارد؟", "کدام بازیکن بیشترین دقیقهٔ بازی را داشته؟"], "en": ["Who are the top 5 scorers and their teams?", "Which goalkeepers have the most clean sheets?", "Which player has played the most minutes?"]},
}


def route(question):
    q = re.sub(r"[\u064b-\u065f\u0670]", "", question.translate(TRANS).casefold()).replace("\u200c", " ")
    q = " ".join(q.split())
    if WRITE.search(q):
        return "refuse_write", "", False
    if UNAVAILABLE.search(q):
        return "refuse_out_of_scope", "", False
    for regex, key in ((VAGUE_TEAM, "team"), (VAGUE_PLAYER, "player")):
        if regex.fullmatch(q):
            return "ask_clarifying_question", key, False
    return None, "", bool(STANDARD.search(q))


def make_trace():
    return {"intent": None, "action": None, "sql": None, "tables": [], "columns": [], "validation": "not_run", "dry_run": "not_run", "execution": "not_run", "database_touched": False, "row_count": 0, "truncated": False, "plan": [], "elapsed_ms": None, "attempts": []}


def summarize(rows, text):
    if not rows:
        return text["empty"]
    # The table contains the complete result. This preview uses only actual cell values.
    preview = " · ".join(text["null"] if value is None else str(value)[:110] for value in rows[0][:6])
    return f'{text["one" if len(rows) == 1 else "many"]} {preview}'


def respond(question, lang, planner, execute=run):
    t = TEXT[lang]
    trace = make_trace()
    out = {"status": "ok", "action": None, "message": "", "columns": [], "rows": [], "suggestions": [], "trace": trace}

    def finish(action, message, intent=None):
        out.update(action=action, message=message)
        trace.update(action=action, intent=intent or action)
        return out

    def fail(code, intent=None):
        out.update(status="error", error_code=code, message=t[code])
        trace["intent"] = intent or trace["intent"]
        return out

    action, key, must_query = route(question)
    if action:
        if key:
            out["suggestions"] = SUGGESTIONS[key][lang]
        return finish(action, t[key or action], key or action)

    repair = None
    touched = False
    force_sql = must_query
    intent = None
    for i in range(2):
        try:
            plan = planner(question, lang, repair=repair, must_query=force_sql)
        except ModelError as exc:
            code = str(exc)
            trace["attempts"].append({"attempt": i + 1, "stage": "model", "detail": code})
            if code == "invalid_model_output" and i == 0:
                repair = {"stage": "output_format", "detail": "Return only the JSON object with all four required string fields."}
                continue
            return fail(code if code in t else "provider_unavailable", intent)
        intent = plan.intent or None
        if plan.action != "answer_from_query":
            if not force_sql or (repair is None and plan.action == "refuse_write"):
                message = plan.clarification.strip() if plan.action == "ask_clarifying_question" else t[plan.action]
                return finish(plan.action, message, intent)
            trace["attempts"].append({"attempt": i + 1, "stage": "routing", "detail": "A standard or repairable report needs a SQL plan."})
            repair = {"stage": "routing", "detail": "The report has a defined metric. Generate SQL instead of clarifying or refusing."}
            continue
        try_trace = make_trace()
        try_trace["sql"] = plan.sql.strip()
        try:
            columns, rows = execute(try_trace["sql"], try_trace)
        except QueryError as exc:
            touched |= try_trace["database_touched"]
            trace.update({k: v for k, v in try_trace.items() if k != "attempts"})
            trace["database_touched"] = touched
            trace["attempts"].append({"attempt": i + 1, "stage": exc.stage, "detail": str(exc)})
            if exc.stage == "execution":
                return fail("query_failed", intent)
            repair = {"stage": exc.stage, "detail": str(exc), "sql": try_trace["sql"]}
            force_sql = True
            continue
        touched |= try_trace["database_touched"]
        trace.update({k: v for k, v in try_trace.items() if k != "attempts"})
        trace["database_touched"] = touched
        trace["attempts"].append({"attempt": i + 1, "stage": "complete", "detail": "passed"})
        out.update(columns=columns, rows=rows)
        return finish(plan.action, summarize(rows, t), intent)
    return fail("query_failed" if trace["sql"] else "invalid_model_output", intent)
