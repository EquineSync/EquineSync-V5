"""One action's audit rows are found through an index, on a real MongoDB with the app's own startup."""


def test_the_rows_of_one_action_are_found_through_the_index(client, isolated_app_database):
    log = isolated_app_database.audit_log
    log.insert_many([
        {"id": "a1", "metadata": {"action_id": "one", "phase": "intent"}},
        {"id": "a2", "metadata": {"action_id": "one", "phase": "outcome"}},
        {"id": "b1", "metadata": {"action_id": "two", "phase": "intent"}},
        {"id": "c1", "metadata": {}}, {"id": "d1"}])
    # The two reads core.audit makes: every row of an action, and its outcome row.
    for query, found in (({"metadata.action_id": "one"}, 2),
                         ({"metadata.action_id": "one", "metadata.phase": "outcome"}, 1)):
        plan = isolated_app_database.command("explain", {"find": "audit_log", "filter": query},
                                             verbosity="executionStats")
        assert "metadata_action_id_1" in str(plan["queryPlanner"]["winningPlan"])
        assert (plan["executionStats"]["nReturned"], plan["executionStats"]["totalDocsExamined"]) == (found, 2)
    index = log.index_information()["metadata_action_id_1"]
    assert index.get("sparse") is True and not index.get("unique")
