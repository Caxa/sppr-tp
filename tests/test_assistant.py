"""Разбор команд помощника по правилам (без Ollama)."""

from core.assistant import AssistantContext, apply_rules, find_entity, match_score

OBJECTS = [
    {"id": 1, "name": "Мост через р. Пахру", "role": "barrier", "cargo": 40, "labor": 3800, "status": "intact"},
    {"id": 2, "name": "Узловая станция Раменское", "role": "node", "cargo": 70, "labor": 2600, "status": "intact"},
    {"id": 3, "name": "Мост через р. Москву у Бронниц", "role": "barrier", "cargo": 62, "labor": 9600, "status": "intact"},
]
BRIGADES = [
    {"id": 1, "name": "1-я восстановительная бригада", "strength": 100, "productivity": 450},
    {"id": 2, "name": "2-я восстановительная бригада", "strength": 100, "productivity": 400},
]


def _ctx(log):
    return AssistantContext(
        get_objects=lambda: OBJECTS,
        get_brigades=lambda: BRIGADES,
        set_object_status=lambda i, s: log.append(("status", i, s)) or True,
        set_brigade_strength=lambda i, v: log.append(("strength", i, v)) or True,
        set_brigade_position=lambda i, a, b: True,
        add_object=lambda d: 0,
        add_brigade=lambda d: 0,
        get_deadline=lambda: 10.0,
        set_deadline=lambda d: log.append(("deadline", d)),
        compute_plan=lambda: {"queue": [], "deadline_days": 10, "feasible": True, "deferred": [], "brigades": [], "opening_days": 0},
    )


def test_fuzzy_match_prefers_specific_name():
    assert find_entity("мост через пахру разрушен", OBJECTS)["id"] == 1
    assert find_entity("Раменское повреждено", OBJECTS)["id"] == 2
    assert find_entity("мост у бронниц уничтожен", OBJECTS)["id"] == 3
    assert find_entity("что-то непонятное", OBJECTS) is None
    assert match_score("пахру", "Мост через р. Пахру") == 1.0


def test_rules_statuses_losses_deadline():
    log = []
    done = apply_rules(
        "Мост через Пахру повреждён, станция Раменское восстановлена. Вторая бригада потеряла 50 процентов. Срок 7 суток",
        _ctx(log),
    )
    assert ("status", 1, "damaged") in log
    assert ("status", 2, "restored") in log
    assert ("strength", 2, 50.0) in log
    assert ("deadline", 7.0) in log
    assert len(done) == 4


def test_rules_brigade_destroyed_and_by_number():
    log = []
    apply_rules("бригада 1 уничтожена", _ctx(log))
    assert ("strength", 1, 0.0) in log


def test_questions_do_not_change_data():
    from core.assistant import is_question, run_assistant

    assert is_question("Что восстанавливаем первым и почему?")
    assert is_question("доложи обстановку")
    assert not is_question("Мост через Пахру повреждён")
    log = []
    run_assistant("Мост через Пахру повреждён?", [], _ctx(log), use_llm=False)
    assert log == []
