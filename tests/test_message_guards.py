"""闲鱼官方机器人 / 系统通知拦截（B8）测试。

覆盖 ID 归一、内置与可配置拦截集合、报文级递归识别，以及
「未知结构按不拦截降级」这条安全底线。
"""

import pytest

from db_manager import db_manager
from utils import message_guards
from utils.message_guards import (
    BUILTIN_BLOCKED_IDS,
    OFFICIAL_BOT_IDS,
    SYSTEM_NOTICE_IDS,
    get_extra_blocked_ids,
    is_blocked_sender,
    message_targets_blocked_account,
    normalize_id,
    parse_extra_ids,
)

OFFICIAL = '2223046249624'
NOTICE = '2222880673631'


@pytest.fixture(autouse=True)
def _clean_state():
    message_guards.clear_cache()
    db_manager.set_system_setting('blocked_message_ids', '')
    message_guards.clear_cache()
    yield
    message_guards.clear_cache()
    db_manager.set_system_setting('blocked_message_ids', '')
    message_guards.clear_cache()


def test_builtin_ids():
    assert OFFICIAL in OFFICIAL_BOT_IDS
    assert NOTICE in SYSTEM_NOTICE_IDS
    assert BUILTIN_BLOCKED_IDS == {OFFICIAL, NOTICE}


def test_normalize_id_variants():
    assert normalize_id(' 2223046249624 ') == '2223046249624'
    assert normalize_id('2223046249624@goofish') == '2223046249624'
    assert normalize_id('2223046249624@Goofish') == '2223046249624'
    assert normalize_id(None) == ''
    assert normalize_id('   ') == ''
    assert normalize_id(2223046249624) == '2223046249624'


def test_parse_extra_ids_accepts_mixed_separators():
    assert parse_extra_ids(' a, b; c\n d ') == {'a', 'b', 'c', 'd'}
    assert parse_extra_ids('x@goofish') == {'x'}
    assert parse_extra_ids('') == frozenset()


def test_extra_ids_read_from_system_settings():
    db_manager.set_system_setting('blocked_message_ids', ' 9999@goofish, 8888 ')
    message_guards.clear_cache()
    assert get_extra_blocked_ids() == {'9999', '8888'}


def test_is_blocked_sender_builtin_and_extra():
    db_manager.set_system_setting('blocked_message_ids', '9999')
    message_guards.clear_cache()

    assert is_blocked_sender(OFFICIAL) is True
    assert is_blocked_sender(f'{NOTICE}@goofish') is True
    assert is_blocked_sender('9999') is True
    assert is_blocked_sender('buyer-1') is False
    assert is_blocked_sender(None, '') is False


def test_message_with_official_sender_is_blocked():
    message = {
        '1': {
            '2': f'{OFFICIAL}@goofish',
            '10': {'senderUserId': OFFICIAL, 'reminderContent': '官方通知'},
        },
    }
    assert message_targets_blocked_account(message) is True


def test_message_with_system_notice_receiver_is_blocked():
    message = {
        '1': {'10': {'senderUserId': 'buyer-1'}},
        'actualReceivers': [f'buyer-1@goofish', f'{NOTICE}@goofish'],
    }
    assert message_targets_blocked_account(message) is True


def test_actual_receivers_as_dicts_are_blocked():
    message = {'actualReceivers': [{'id': OFFICIAL, 'role': 'receiver'}]}
    assert message_targets_blocked_account(message) is True


def test_normal_buyer_message_is_not_blocked():
    message = {
        '1': {
            '2': 'buyer-1@goofish',
            '10': {'senderUserId': 'buyer-1', 'reminderContent': '在吗'},
        },
    }
    assert message_targets_blocked_account(message) is False


def test_extra_configured_sender_is_blocked():
    db_manager.set_system_setting('blocked_message_ids', '7777')
    message_guards.clear_cache()
    message = {'1': {'10': {'senderUserId': '7777', 'reminderContent': 'hi'}}}
    assert message_targets_blocked_account(message) is True


def test_non_dict_message_is_not_blocked():
    assert message_targets_blocked_account(None) is False
    assert message_targets_blocked_account('plain text') is False
    assert message_targets_blocked_account([OFFICIAL]) is False


def test_deep_nesting_does_not_crash_or_false_positive():
    node = {'senderUserId': OFFICIAL}
    for _ in range(12):
        node = {'nested': node}
    # 超过深度上限：识别不到就按不拦截处理，不能抛异常
    assert message_targets_blocked_account(node) is False
