import copy
import json
import sqlite3

from purrai import public_policy
from purrai.schemas import RuleInput


def test_export_only_includes_explicitly_published_targets_and_current_dispositions(tmp_path, monkeypatch):
    profile = copy.deepcopy(public_policy.published())
    account = {"kind": "block_target", "value": "account:arbitrary_public_account", "penalty": "ban"}
    invite = {"kind": "block_target", "value": "invite:ArbitraryPublic1234", "penalty": "ban"}
    mention = {"kind": "block_mention", "value": "ArbitraryMention", "penalty": "delete"}
    profile["rules"] = [account, invite, mention]
    monkeypatch.setattr(public_policy, "published", lambda: profile)
    saved = [
        {**account, "value": "https://t.me/ARBITRARY_PUBLIC_ACCOUNT", "origin": "learned", "enabled": False},
        {**invite, "penalty": "permanent_mute", "origin": "learned", "sources": ["private-audit"]},
        {**mention, "value": "@arbitrarymention"},
        {"kind": "block_target", "value": "account:unpublished_account", "origin": "learned"},
        {"kind": "block_target", "value": "invite:UnpublishedInvite1234"},
    ]
    path = tmp_path / "public.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE shared_policy (id INTEGER, settings TEXT, rules TEXT, business_rules TEXT)")
        db.execute("INSERT INTO shared_policy VALUES (1,?,?,?)", tuple(json.dumps(value) for value in (
            profile["settings"], saved, profile["business_rules"])))
    exported = public_policy.export_public(path)
    assert exported["rules"] == [RuleInput.model_validate(row).model_dump(exclude_defaults=True) for row in saved[:3]]
    assert all("sources" not in row and "origin" not in row for row in exported["rules"])
    with sqlite3.connect(path) as db:
        db.execute("UPDATE shared_policy SET rules='[]'")
    assert public_policy.export_public(path)["rules"] == []
