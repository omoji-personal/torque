import pytest

from jsc_memory import recall, vocab


def test_exclude_entire_escaped_word_from_lesson_matching():
    command = r"torque data update --values Description=Annual\ Flow -o acme"
    assert vocab.without_org_names(command) == "torque data update --values -o"


def test_inferred_matchers_recognize_disjunction_errors():
    for text in ("Disjunctions are not supported", "Disjunction not supported"):
        assert vocab.error_matches(vocab.errors(text)[0], vocab.normal_error(text))


def test_similar_codes_are_not_shared_wording():
    assert not vocab.shares_wording("INVALID_FIELD", "INVALID_FIELD_FOR_INSERT_UPDATE")


def test_component_name_is_a_single_identifier():
    _, types = vocab.for_command("sf project deploy start --metadata Flow:Update_CustomField_Flow")
    assert types == ["Flow"]


def test_custom_fields_keep_standard_object_name():
    assert vocab.keywords("Account.Region__c") == ["Account.Region__c"]


def test_a_folder_after_a_source_option_gives_its_type():
    for command in ("sf project deploy start --source-dir permissionsets", "sf project deploy start --source-dir=permissionsets",
                    "sf project deploy start -d ./permissionsets", 'sf project deploy start -d "permissionsets"'):
        assert vocab.command_members(command) == ["PermissionSet"], command
    assert vocab.command_members("sf project deploy start -d flows layouts --metadata=Report:X") == ["Flow", "Layout", "Report"]
    assert vocab.command_members("mkdir reports") == []


def test_a_topic_keeps_the_dot_of_a_file_name():
    assert vocab.topic_terms(["package.xml"]) == (["deploy"], [], [])
    assert vocab.topic_terms(["the", "package.xml", "order"])[0] == ["deploy"]
    assert vocab.topic_terms(["notes.txt"]) == ([], [], ["notes", "txt"])


@pytest.mark.parametrize("command,kind", [
    ('sf project deploy start --source-dir="permissionsets"', "PermissionSet"),
    ("torque deploy --metadata='Report:Acme'", "Report"),
    (r"sf project deploy start -dforce-app\main\default\permissionsets", "PermissionSet"),
    ("torque deploy -pforce-app/main/default/classes", "ApexClass"),
    ("sfdx force:source:deploy -ppermissionsets", "PermissionSet"),
    (r"C:\acme\sf.cmd project deploy start -d permissionsets", "PermissionSet"),
    (r'"C:\acme tools\sf.cmd" project deploy start -d permissionsets', "PermissionSet"),
    ("sf apex run -fforce-app/main/default/classes/Acme.cls", "ApexClass"),
])
def test_quoted_and_attached_members_reach_recall(command, kind):
    assert recall.build_query(command=command).touched == [kind]


@pytest.mark.parametrize("command", ["mkdir -p reports", "test -d classes", "echo sf -p permissionsets",
                                     "mkdir -p=reports", "sf project deploy start && mkdir -p reports"])
def test_short_folder_options_belong_to_the_command(command):
    assert vocab.command_members(command) == []


def test_hyphenated_task_before_a_file_extension():
    assert vocab.topic_terms(["sandbox-refresh.md"]) == (["sandbox-refresh"], [], [])
    assert vocab.topic_terms(["data-load.md", "package.xml"]) == (["data-load", "deploy"], [], [])
