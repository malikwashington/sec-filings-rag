_JUDGE_GRADES = ("answers", "part", "related")


def _judge_grades(value, count):
    if (
        not isinstance(value, dict)
        or value.keys() != {"items", "none_answer"}
        or type(value["none_answer"]) is not bool
        or not isinstance(value["items"], list)
        or len(value["items"]) > 10
    ):
        return None

    grades = {}
    for item in value["items"]:
        if not isinstance(item, dict) or item.keys() != {"n", "grade"}:
            return None
        number, grade = item["n"], item["grade"]
        if (
            type(number) is not int
            or not 1 <= number <= count
            or number in grades
            or grade not in _JUDGE_GRADES
        ):
            return None
        grades[number] = grade
    return grades


def judge(client_call, model, question, company, topic, passages, rubric) -> dict:
    user = f"Question: {question}"
    if topic and topic != question:
        user += f"\nTopic: {topic}"
    candidates = [
        f"[{number}] {company['name']} ({company['ticker']}), "
        f"form {passage['form']}, filed {passage['filed']}\n{passage['text'][:1200]}"
        for number, passage in enumerate(passages, 1)
    ]
    user += "\n\nCandidates:\n" + "\n\n".join(candidates)
    reply = client_call(model, rubric["text"], user, rubric["schema"])
    status, reason = reply["status"], reply["reason"]
    handles = [passage["handle"] for passage in passages]

    grades = None
    if status == "ok":
        grades = _judge_grades(reply["value"], len(handles))
        if grades is None:
            status, reason = "unscored", "invalid judge ranking"

    if grades is None:
        default_grade = "unscored"
        grades = {}
        none_answer = None
        forward = handles[:6]
    else:
        status = "scored"
        default_grade = "not relevant"
        none_answer = reply["value"]["none_answer"]
        forward = [
            handles[number - 1]
            for priority in _JUDGE_GRADES
            for number, grade in grades.items()
            if grade == priority
        ][:6]

    return {
        "status": status,
        "grades": [
            {"handle": handle, "grade": grades.get(number, default_grade)}
            for number, handle in enumerate(handles, 1)
        ],
        "none_answer": none_answer,
        "forward": forward,
        "usage": reply["usage"],
        "cost_usd": reply["cost_usd"],
        "reason": reason,
    }
