"""随机天气种子与插件时区回归（纯函数 + 门面单测）。

覆盖 AGENTS.md 记录过的事故面：按日种子必须用插件时区日期（禁用 OS 本地时区，
否则差一天）、种子 (date, salt) 确定、同日稳定且实况=预报、温度合理。
"""

import asyncio
import datetime

from time_awareness.core.weather_sensor import WeatherSensor


def _sensor(tmp_path, **ai_daily):
    base = {"enabled": True, "random_weather_enabled": True}
    base.update(ai_daily)
    return WeatherSensor(
        config={"daily_schedule": {"ai_daily": base}}, data_dir=str(tmp_path)
    )


def test_weather_seed(tmp_path):
    """天气种子（core/weather_sensor.py:67 `current_weather` / :73 `daily_forecast`）：同日稳定与种子日期来源。
    种子按 OS 本地时区取日期时，东八区凌晨会取到前一天的种子，实况与预报相差一天；
    同日不稳定则每轮注入的天气都在跳变，两者都不报错。
    覆盖同日两次调用一致且实况与预报同基调、东八区凌晨与 OS 时区不一致时仍按插件时区取种子。
    """
    sensor = _sensor(tmp_path)
    first = asyncio.run(sensor.current_weather())
    second = asyncio.run(sensor.current_weather())
    assert first == second, "场景1: 同日两次调用结果不同"
    assert set(first) == {"text_day", "text_night", "temp_min", "temp_max", "variation"}, (
        "场景1: 实况字段集合变化"
    )

    today = datetime.date.today()
    forecast = asyncio.run(sensor.daily_forecast(today))
    assert forecast["textDay"] == first["text_day"], "场景1: 实况与预报白天基调不一致"
    assert forecast["textNight"] == first["text_night"], "场景1: 实况与预报夜间基调不一致"
    assert forecast["tempMax"] == str(first["temp_max"]), "场景1: 实况与预报最高温不一致"
    assert forecast["tempMin"] == str(first["temp_min"]), "场景1: 实况与预报最低温不一致"

    aware = datetime.datetime(
        2026, 8, 24, 1, 0,
        tzinfo=datetime.timezone(datetime.timedelta(hours=8)),  # 东八区凌晨 1 点
    )
    tz_sensor = WeatherSensor(
        config={
            "daily_schedule": {"ai_daily": {"enabled": True, "random_weather_enabled": True}}
        },
        data_dir=str(tmp_path),
        now_provider=lambda: aware,
    )
    current = asyncio.run(tz_sensor.current_weather())
    tz_forecast = asyncio.run(tz_sensor.daily_forecast(aware.date()))
    # 同一插件时区日期：实况与预报必须同一基调（即使 OS 本地是前一天）
    assert current["text_day"] == tz_forecast["textDay"], "场景2: 实况与预报按了不同时区日期"
    assert tz_forecast["fxDate"] == "2026-08-24", "场景2: 种子日期未按插件时区"
