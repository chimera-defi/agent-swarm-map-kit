"""Optional local CSV import for replay figures."""
import csv
import io
import os
PROVIDERS = (("tokens_claude", "Claude"), ("tokens_codex", "Codex"), ("tokens_deepseek", "DeepSeek"),
             ("tokens_devin", "Devin"), ("tokens_gemini", "Gemini"), ("tokens_grok", "Grok"),
             ("tokens_subq", "SubQ"), ("tokens_free", "Free models"), ("tokens_other", "Other"))
LABELS = tuple(label for _column, label in PROVIDERS)


def _text():
    path = os.environ.get("TOKEN_STUDY_CSV")
    if path:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    return ""


def replay_fields(days):
    """-> {"usage": [[day index, provider, tokens]], "study": {"to": last day covered, "partial": bool}}."""
    text = _text()
    if not text:
        return {"usage": [], "study": {"to": "", "partial": False}}
    reader = csv.DictReader(io.StringIO(text))
    missing = {"date", "day_status", *(column for column, _label in PROVIDERS)} - set(reader.fieldnames or ())
    if missing:
        raise ValueError("token usage study lacks columns %s" % sorted(missing))
    rows = {r["date"]: r for r in reader}
    usage, to, partial = [], "", False
    for i, day in enumerate(days):
        row = rows.get(day)
        if row is None:
            continue
        to, partial = day, row["day_status"] != "complete"
        usage.extend([i, label, int(row[column])] for column, label in PROVIDERS if int(row[column] or 0))
    if not to:
        raise ValueError("token usage study covers none of the replay days")
    return {"usage": usage, "study": {"to": to, "partial": partial}}
