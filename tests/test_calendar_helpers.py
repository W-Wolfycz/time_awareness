"""日历命令展示助手 `describe_repeat` 的文案守卫。"""

from time_awareness.commands.calendar_helpers import describe_repeat


def test_describe_repeat():
    """测 commands/calendar_helpers.py `describe_repeat` 的两档文案。

    改错会怎样：「仅当年」不显示或旧的 1-4 显示成别的说法，/calendar show 与 add 回执会把
    一次性事项描述成每年（或反之），用户以为记下了年年重复的纪念日，实际只有当年生效。
    覆盖分支：-1 每年 / 0 仅当年 / 旧档位 1-4 按每年 / None 与越界值按仅当年。
    """
    assert describe_repeat(-1) == "（每年）", "永久应显示每年"
    assert describe_repeat(0) == "（仅当年）", "仅当年必须显式说明，不能留空"
    assert describe_repeat(2) == "（每年）", "旧档位 1-4 已按永久处理"
    assert describe_repeat(None) == "（仅当年）", "非数值按仅当年显示"
    assert describe_repeat(99) == "（仅当年）", "越界值按仅当年显示"
