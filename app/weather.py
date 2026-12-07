from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request


WEATHER_WORDS = (
    "天气",
    "气温",
    "温度",
    "穿什么",
    "怎么穿",
    "下雨",
    "带伞",
    "冷不冷",
    "热不热",
)


def has_weather_intent(text: str) -> bool:
    return any(word in (text or "") for word in WEATHER_WORDS)


def extract_city(text: str) -> str:
    text = text or ""
    positions = [
        text.find(word)
        for word in ("气温", "温度", "天气", "下雨", "冷不冷", "热不热", "穿什么", "怎么穿")
        if word in text
    ]
    if not positions:
        return ""
    prefix = text[:min(positions)]
    prefix = re.split(r"[，。！？,.!?：:\s]", prefix)[-1]
    for marker in ("查一下", "查查", "查", "问问", "问一下", "问", "看看", "关于", "去", "到", "在"):
        index = prefix.rfind(marker)
        if index >= 0:
            prefix = prefix[index + len(marker):]
    for suffix in ("今天", "明天", "现在", "今日", "建议", "应该", "需要"):
        if prefix.endswith(suffix):
            prefix = prefix[:-len(suffix)]
    prefix = prefix.strip("，。！？,.!?：: ")
    if 2 <= len(prefix) <= 10 and re.fullmatch(r"[\u4e00-\u9fff]+", prefix):
        return prefix
    return ""


WEATHER_CODES = {
    0: "晴",
    1: "大致晴朗",
    2: "局部多云",
    3: "阴",
    45: "有雾",
    48: "雾凇",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "较强毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    80: "阵雨",
    81: "较强阵雨",
    82: "强阵雨",
    95: "雷暴",
    96: "雷暴伴冰雹",
    99: "强雷暴伴冰雹",
}


def clothing_advice(temp_min: float, temp_max: float, rain_probability: float) -> str:
    if temp_min <= 5:
        advice = "天气较冷，建议穿厚外套或羽绒服，注意保暖"
    elif temp_min <= 12:
        advice = "早晚偏凉，建议穿外套或针织衫，里面搭长袖"
    elif temp_max <= 20:
        advice = "温度适中，建议长袖或薄外套，早晚可加一件"
    elif temp_max <= 27:
        advice = "比较舒适，建议轻薄长袖或短袖"
    elif temp_max <= 32:
        advice = "偏热，建议透气短袖和轻薄衣物"
    else:
        advice = "天气炎热，建议宽松透气的夏装，注意防晒补水"
    if rain_probability >= 50:
        advice += "；降水概率较高，记得带伞"
    return advice


class WeatherService:
    def __init__(self, cache_seconds: int = 600):
        self.cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, str]] = {}

    @staticmethod
    def _get_json(url: str) -> dict:
        request = urllib.request.Request(url, headers={"User-Agent": "WeChatLLMAgent/1.0"})
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))

    def lookup(self, city: str) -> str:
        city = city.strip().removesuffix("市")
        now = time.time()
        cached = self._cache.get(city)
        if cached and now - cached[0] < self.cache_seconds:
            return cached[1]

        geo_url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(
            {"name": city, "count": 1, "language": "zh", "format": "json"}
        )
        geo = self._get_json(geo_url)
        results = geo.get("results") or []
        if not results:
            raise ValueError(f"没有找到城市：{city}")
        place = results[0]
        weather_url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(
            {
                "latitude": place["latitude"],
                "longitude": place["longitude"],
                "current": "temperature_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,relative_humidity_2m",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "Asia/Shanghai",
                "forecast_days": 1,
            }
        )
        data = self._get_json(weather_url)
        current = data.get("current") or {}
        daily = data.get("daily") or {}
        code = int(current.get("weather_code") or 0)
        condition = WEATHER_CODES.get(code, f"天气代码 {code}")
        temp_min = float((daily.get("temperature_2m_min") or [0])[0])
        temp_max = float((daily.get("temperature_2m_max") or [0])[0])
        rain_probability = float((daily.get("precipitation_probability_max") or [0])[0])
        region = "".join(
            part for part in (str(place.get("country") or ""), str(place.get("admin1") or ""))
            if part and part != "中国"
        )
        city_label = f"{region}{place.get('name') or city}" if region else str(place.get("name") or city)
        text = (
            f"{city_label}实时天气：{condition}，当前 {float(current.get('temperature_2m') or 0):.1f}℃，"
            f"体感 {float(current.get('apparent_temperature') or 0):.1f}℃，"
            f"湿度 {int(current.get('relative_humidity_2m') or 0)}%，"
            f"风速 {float(current.get('wind_speed_10m') or 0):.1f} km/h。"
            f"今日最低 {temp_min:.1f}℃、最高 {temp_max:.1f}℃，"
            f"最高降水概率 {rain_probability:.0f}%。"
            + clothing_advice(temp_min, temp_max, rain_probability)
            + "。数据来源：Open-Meteo。"
        )
        self._cache[city] = (now, text)
        return text

