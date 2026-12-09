"""llm/json_response.py 的 JSON 数据块转义测试。"""

from time_awareness.llm.json_response import json_block


def test_json_block_escapes_angle_brackets():
    """测 ``json_block``（llm/json_response.py:47）。

    改错会怎样：漏掉尖括号转义后，人设或评论里带的 ``<`` 能提前闭合插件标记块，后续解析
    会把注入内容当成块边界读进去——串味是静默的，跑一遍看不出任何异常。
    覆盖分支：含 ``<`` / ``>`` 的单个 value → 标记本身保留，正文里的尖括号全部转成
    ``\\u003c`` / ``\\u003e``。
    """
    block = json_block("NAME", {"x": "<tag>"})
    assert "<NAME>" in block and "</NAME>" in block, "场景1: 标记包裹不能丢"
    assert "\\u003ctag\\u003e" in block, "场景1: 正文尖括号必须转义"
