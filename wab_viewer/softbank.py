"""Legacy SoftBank emoji, as stored by early iOS and WhatsApp builds (until about 2015).

Those messages keep their emoji as characters of the Unicode private use area (U+E001-U+E537),
which no current font draws: the chat shows empty boxes or nothing. The viewer converts them to
the standard Unicode emoji in every JSON response; the databases are not touched.

Mapping generated from the "softbank" field of emoji-data by Cal Henderson
(https://github.com/iamcal/emoji-data, MIT License).
"""

from __future__ import annotations

import re

try:
    from flask.json.provider import DefaultJSONProvider
except ImportError:  # Flask missing: create_app() raises its own error first
    DefaultJSONProvider = object

SOFTBANK_TO_UNICODE: dict[int, str] = {
    0xE001: "\U0001f466",  # 👦
    0xE002: "\U0001f467",  # 👧
    0xE003: "\U0001f48b",  # 💋
    0xE004: "\U0001f468",  # 👨
    0xE005: "\U0001f469",  # 👩
    0xE006: "\U0001f455",  # 👕
    0xE007: "\U0001f45f",  # 👟
    0xE008: "\U0001f4f7",  # 📷
    0xE009: "\u260e\ufe0f",  # ☎️
    0xE00A: "\U0001f4f1",  # 📱
    0xE00B: "\U0001f4e0",  # 📠
    0xE00C: "\U0001f4bb",  # 💻
    0xE00D: "\U0001f44a",  # 👊
    0xE00E: "\U0001f44d",  # 👍
    0xE00F: "\u261d\ufe0f",  # ☝️
    0xE010: "\u270a",  # ✊
    0xE011: "\u270c\ufe0f",  # ✌️
    0xE012: "\u270b",  # ✋
    0xE013: "\U0001f3bf",  # 🎿
    0xE014: "\u26f3",  # ⛳
    0xE015: "\U0001f3be",  # 🎾
    0xE016: "\u26be",  # ⚾
    0xE017: "\U0001f3c4",  # 🏄
    0xE018: "\u26bd",  # ⚽
    0xE019: "\U0001f41f",  # 🐟
    0xE01A: "\U0001f434",  # 🐴
    0xE01B: "\U0001f697",  # 🚗
    0xE01C: "\u26f5",  # ⛵
    0xE01D: "\u2708\ufe0f",  # ✈️
    0xE01E: "\U0001f683",  # 🚃
    0xE01F: "\U0001f685",  # 🚅
    0xE020: "\u2753",  # ❓
    0xE021: "\u2757",  # ❗
    0xE022: "\u2764\ufe0f",  # ❤️
    0xE023: "\U0001f494",  # 💔
    0xE024: "\U0001f550",  # 🕐
    0xE025: "\U0001f551",  # 🕑
    0xE026: "\U0001f552",  # 🕒
    0xE027: "\U0001f553",  # 🕓
    0xE028: "\U0001f554",  # 🕔
    0xE029: "\U0001f555",  # 🕕
    0xE02A: "\U0001f556",  # 🕖
    0xE02B: "\U0001f557",  # 🕗
    0xE02C: "\U0001f558",  # 🕘
    0xE02D: "\U0001f559",  # 🕙
    0xE02E: "\U0001f55a",  # 🕚
    0xE02F: "\U0001f55b",  # 🕛
    0xE030: "\U0001f338",  # 🌸
    0xE031: "\U0001f531",  # 🔱
    0xE032: "\U0001f339",  # 🌹
    0xE033: "\U0001f384",  # 🎄
    0xE034: "\U0001f48d",  # 💍
    0xE035: "\U0001f48e",  # 💎
    0xE036: "\U0001f3e0",  # 🏠
    0xE037: "\u26ea",  # ⛪
    0xE038: "\U0001f3e2",  # 🏢
    0xE039: "\U0001f689",  # 🚉
    0xE03A: "\u26fd",  # ⛽
    0xE03B: "\U0001f5fb",  # 🗻
    0xE03C: "\U0001f3a4",  # 🎤
    0xE03D: "\U0001f3a5",  # 🎥
    0xE03E: "\U0001f3b5",  # 🎵
    0xE03F: "\U0001f511",  # 🔑
    0xE040: "\U0001f3b7",  # 🎷
    0xE041: "\U0001f3b8",  # 🎸
    0xE042: "\U0001f3ba",  # 🎺
    0xE043: "\U0001f374",  # 🍴
    0xE044: "\U0001f378",  # 🍸
    0xE045: "\u2615",  # ☕
    0xE046: "\U0001f370",  # 🍰
    0xE047: "\U0001f37a",  # 🍺
    0xE048: "\u26c4",  # ⛄
    0xE049: "\u2601\ufe0f",  # ☁️
    0xE04A: "\u2600\ufe0f",  # ☀️
    0xE04B: "\u2614",  # ☔
    0xE04C: "\U0001f319",  # 🌙
    0xE04D: "\U0001f304",  # 🌄
    0xE04E: "\U0001f47c",  # 👼
    0xE04F: "\U0001f431",  # 🐱
    0xE050: "\U0001f42f",  # 🐯
    0xE051: "\U0001f43b",  # 🐻
    0xE052: "\U0001f436",  # 🐶
    0xE053: "\U0001f42d",  # 🐭
    0xE054: "\U0001f433",  # 🐳
    0xE055: "\U0001f427",  # 🐧
    0xE056: "\U0001f60a",  # 😊
    0xE057: "\U0001f603",  # 😃
    0xE058: "\U0001f61e",  # 😞
    0xE059: "\U0001f620",  # 😠
    0xE05A: "\U0001f4a9",  # 💩
    0xE101: "\U0001f4eb",  # 📫
    0xE102: "\U0001f4ee",  # 📮
    0xE103: "\U0001f4e9",  # 📩
    0xE104: "\U0001f4f2",  # 📲
    0xE105: "\U0001f61c",  # 😜
    0xE106: "\U0001f60d",  # 😍
    0xE107: "\U0001f631",  # 😱
    0xE108: "\U0001f613",  # 😓
    0xE109: "\U0001f435",  # 🐵
    0xE10A: "\U0001f419",  # 🐙
    0xE10B: "\U0001f437",  # 🐷
    0xE10C: "\U0001f47d",  # 👽
    0xE10D: "\U0001f680",  # 🚀
    0xE10E: "\U0001f451",  # 👑
    0xE10F: "\U0001f4a1",  # 💡
    0xE110: "\U0001f340",  # 🍀
    0xE111: "\U0001f48f",  # 💏
    0xE112: "\U0001f381",  # 🎁
    0xE113: "\U0001f52b",  # 🔫
    0xE114: "\U0001f50d",  # 🔍
    0xE115: "\U0001f3c3",  # 🏃
    0xE116: "\U0001f528",  # 🔨
    0xE117: "\U0001f386",  # 🎆
    0xE118: "\U0001f341",  # 🍁
    0xE119: "\U0001f342",  # 🍂
    0xE11A: "\U0001f47f",  # 👿
    0xE11B: "\U0001f47b",  # 👻
    0xE11C: "\U0001f480",  # 💀
    0xE11D: "\U0001f525",  # 🔥
    0xE11E: "\U0001f4bc",  # 💼
    0xE11F: "\U0001f4ba",  # 💺
    0xE120: "\U0001f354",  # 🍔
    0xE121: "\u26f2",  # ⛲
    0xE122: "\u26fa",  # ⛺
    0xE123: "\u2668\ufe0f",  # ♨️
    0xE124: "\U0001f3a1",  # 🎡
    0xE125: "\U0001f3ab",  # 🎫
    0xE126: "\U0001f4bf",  # 💿
    0xE127: "\U0001f4c0",  # 📀
    0xE128: "\U0001f4fb",  # 📻
    0xE129: "\U0001f4fc",  # 📼
    0xE12A: "\U0001f4fa",  # 📺
    0xE12B: "\U0001f47e",  # 👾
    0xE12C: "\u303d\ufe0f",  # 〽️
    0xE12D: "\U0001f004",  # 🀄
    0xE12E: "\U0001f19a",  # 🆚
    0xE12F: "\U0001f4b0",  # 💰
    0xE130: "\U0001f3af",  # 🎯
    0xE131: "\U0001f3c6",  # 🏆
    0xE132: "\U0001f3c1",  # 🏁
    0xE133: "\U0001f3b0",  # 🎰
    0xE134: "\U0001f40e",  # 🐎
    0xE135: "\U0001f6a4",  # 🚤
    0xE136: "\U0001f6b2",  # 🚲
    0xE137: "\U0001f6a7",  # 🚧
    0xE138: "\U0001f6b9",  # 🚹
    0xE139: "\U0001f6ba",  # 🚺
    0xE13A: "\U0001f6bc",  # 🚼
    0xE13B: "\U0001f489",  # 💉
    0xE13C: "\U0001f4a4",  # 💤
    0xE13D: "\u26a1",  # ⚡
    0xE13E: "\U0001f460",  # 👠
    0xE13F: "\U0001f6c0",  # 🛀
    0xE140: "\U0001f6bd",  # 🚽
    0xE141: "\U0001f50a",  # 🔊
    0xE142: "\U0001f4e2",  # 📢
    0xE143: "\U0001f38c",  # 🎌
    0xE144: "\U0001f512",  # 🔒
    0xE145: "\U0001f513",  # 🔓
    0xE146: "\U0001f306",  # 🌆
    0xE147: "\U0001f373",  # 🍳
    0xE148: "\U0001f4d6",  # 📖
    0xE149: "\U0001f4b1",  # 💱
    0xE14A: "\U0001f4b9",  # 💹
    0xE14B: "\U0001f4e1",  # 📡
    0xE14C: "\U0001f4aa",  # 💪
    0xE14D: "\U0001f3e6",  # 🏦
    0xE14E: "\U0001f6a5",  # 🚥
    0xE14F: "\U0001f17f\ufe0f",  # 🅿️
    0xE150: "\U0001f68f",  # 🚏
    0xE151: "\U0001f6bb",  # 🚻
    0xE152: "\U0001f46e",  # 👮
    0xE153: "\U0001f3e3",  # 🏣
    0xE154: "\U0001f3e7",  # 🏧
    0xE155: "\U0001f3e5",  # 🏥
    0xE156: "\U0001f3ea",  # 🏪
    0xE157: "\U0001f3eb",  # 🏫
    0xE158: "\U0001f3e8",  # 🏨
    0xE159: "\U0001f68c",  # 🚌
    0xE15A: "\U0001f695",  # 🚕
    0xE201: "\U0001f6b6",  # 🚶
    0xE202: "\U0001f6a2",  # 🚢
    0xE203: "\U0001f201",  # 🈁
    0xE204: "\U0001f49f",  # 💟
    0xE205: "\u2734\ufe0f",  # ✴️
    0xE206: "\u2733\ufe0f",  # ✳️
    0xE207: "\U0001f51e",  # 🔞
    0xE208: "\U0001f6ad",  # 🚭
    0xE209: "\U0001f530",  # 🔰
    0xE20A: "\u267f",  # ♿
    0xE20B: "\U0001f4f6",  # 📶
    0xE20C: "\u2665\ufe0f",  # ♥️
    0xE20D: "\u2666\ufe0f",  # ♦️
    0xE20E: "\u2660\ufe0f",  # ♠️
    0xE20F: "\u2663\ufe0f",  # ♣️
    0xE210: "\u0023\ufe0f\u20e3",  # #️⃣
    0xE211: "\u27bf",  # ➿
    0xE212: "\U0001f195",  # 🆕
    0xE213: "\U0001f199",  # 🆙
    0xE214: "\U0001f192",  # 🆒
    0xE215: "\U0001f236",  # 🈶
    0xE216: "\U0001f21a",  # 🈚
    0xE217: "\U0001f237\ufe0f",  # 🈷️
    0xE218: "\U0001f238",  # 🈸
    0xE219: "\U0001f534",  # 🔴
    0xE21A: "\U0001f532",  # 🔲
    0xE21B: "\U0001f533",  # 🔳
    0xE21C: "\u0031\ufe0f\u20e3",  # 1️⃣
    0xE21D: "\u0032\ufe0f\u20e3",  # 2️⃣
    0xE21E: "\u0033\ufe0f\u20e3",  # 3️⃣
    0xE21F: "\u0034\ufe0f\u20e3",  # 4️⃣
    0xE220: "\u0035\ufe0f\u20e3",  # 5️⃣
    0xE221: "\u0036\ufe0f\u20e3",  # 6️⃣
    0xE222: "\u0037\ufe0f\u20e3",  # 7️⃣
    0xE223: "\u0038\ufe0f\u20e3",  # 8️⃣
    0xE224: "\u0039\ufe0f\u20e3",  # 9️⃣
    0xE225: "\u0030\ufe0f\u20e3",  # 0️⃣
    0xE226: "\U0001f250",  # 🉐
    0xE227: "\U0001f239",  # 🈹
    0xE228: "\U0001f202\ufe0f",  # 🈂️
    0xE229: "\U0001f194",  # 🆔
    0xE22A: "\U0001f235",  # 🈵
    0xE22B: "\U0001f233",  # 🈳
    0xE22C: "\U0001f22f",  # 🈯
    0xE22D: "\U0001f23a",  # 🈺
    0xE22E: "\U0001f446",  # 👆
    0xE22F: "\U0001f447",  # 👇
    0xE230: "\U0001f448",  # 👈
    0xE231: "\U0001f449",  # 👉
    0xE232: "\u2b06\ufe0f",  # ⬆️
    0xE233: "\u2b07\ufe0f",  # ⬇️
    0xE234: "\u27a1\ufe0f",  # ➡️
    0xE235: "\u2b05\ufe0f",  # ⬅️
    0xE236: "\u2197\ufe0f",  # ↗️
    0xE237: "\u2196\ufe0f",  # ↖️
    0xE238: "\u2198\ufe0f",  # ↘️
    0xE239: "\u2199\ufe0f",  # ↙️
    0xE23A: "\u25b6\ufe0f",  # ▶️
    0xE23B: "\u25c0\ufe0f",  # ◀️
    0xE23C: "\u23e9",  # ⏩
    0xE23D: "\u23ea",  # ⏪
    0xE23E: "\U0001f52f",  # 🔯
    0xE23F: "\u2648",  # ♈
    0xE240: "\u2649",  # ♉
    0xE241: "\u264a",  # ♊
    0xE242: "\u264b",  # ♋
    0xE243: "\u264c",  # ♌
    0xE244: "\u264d",  # ♍
    0xE245: "\u264e",  # ♎
    0xE246: "\u264f",  # ♏
    0xE247: "\u2650",  # ♐
    0xE248: "\u2651",  # ♑
    0xE249: "\u2652",  # ♒
    0xE24A: "\u2653",  # ♓
    0xE24B: "\u26ce",  # ⛎
    0xE24C: "\U0001f51d",  # 🔝
    0xE24D: "\U0001f197",  # 🆗
    0xE24E: "\u00a9\ufe0f",  # ©️
    0xE24F: "\u00ae\ufe0f",  # ®️
    0xE250: "\U0001f4f3",  # 📳
    0xE251: "\U0001f4f4",  # 📴
    0xE252: "\u26a0\ufe0f",  # ⚠️
    0xE253: "\U0001f481",  # 💁
    0xE301: "\U0001f4dd",  # 📝
    0xE302: "\U0001f454",  # 👔
    0xE303: "\U0001f33a",  # 🌺
    0xE304: "\U0001f337",  # 🌷
    0xE305: "\U0001f33b",  # 🌻
    0xE306: "\U0001f490",  # 💐
    0xE307: "\U0001f334",  # 🌴
    0xE308: "\U0001f335",  # 🌵
    0xE309: "\U0001f6be",  # 🚾
    0xE30A: "\U0001f3a7",  # 🎧
    0xE30B: "\U0001f376",  # 🍶
    0xE30C: "\U0001f37b",  # 🍻
    0xE30D: "\u3297\ufe0f",  # ㊗️
    0xE30E: "\U0001f6ac",  # 🚬
    0xE30F: "\U0001f48a",  # 💊
    0xE310: "\U0001f388",  # 🎈
    0xE311: "\U0001f4a3",  # 💣
    0xE312: "\U0001f389",  # 🎉
    0xE313: "\u2702\ufe0f",  # ✂️
    0xE314: "\U0001f380",  # 🎀
    0xE315: "\u3299\ufe0f",  # ㊙️
    0xE316: "\U0001f4bd",  # 💽
    0xE317: "\U0001f4e3",  # 📣
    0xE318: "\U0001f452",  # 👒
    0xE319: "\U0001f457",  # 👗
    0xE31A: "\U0001f461",  # 👡
    0xE31B: "\U0001f462",  # 👢
    0xE31C: "\U0001f484",  # 💄
    0xE31D: "\U0001f485",  # 💅
    0xE31E: "\U0001f486",  # 💆
    0xE31F: "\U0001f487",  # 💇
    0xE320: "\U0001f488",  # 💈
    0xE321: "\U0001f458",  # 👘
    0xE322: "\U0001f459",  # 👙
    0xE323: "\U0001f45c",  # 👜
    0xE324: "\U0001f3ac",  # 🎬
    0xE325: "\U0001f514",  # 🔔
    0xE326: "\U0001f3b6",  # 🎶
    0xE327: "\U0001f493",  # 💓
    0xE328: "\U0001f497",  # 💗
    0xE329: "\U0001f498",  # 💘
    0xE32A: "\U0001f499",  # 💙
    0xE32B: "\U0001f49a",  # 💚
    0xE32C: "\U0001f49b",  # 💛
    0xE32D: "\U0001f49c",  # 💜
    0xE32E: "\u2728",  # ✨
    0xE32F: "\u2b50",  # ⭐
    0xE330: "\U0001f4a8",  # 💨
    0xE331: "\U0001f4a6",  # 💦
    0xE332: "\u2b55",  # ⭕
    0xE333: "\u274c",  # ❌
    0xE334: "\U0001f4a2",  # 💢
    0xE335: "\U0001f31f",  # 🌟
    0xE336: "\u2754",  # ❔
    0xE337: "\u2755",  # ❕
    0xE338: "\U0001f375",  # 🍵
    0xE339: "\U0001f35e",  # 🍞
    0xE33A: "\U0001f366",  # 🍦
    0xE33B: "\U0001f35f",  # 🍟
    0xE33C: "\U0001f361",  # 🍡
    0xE33D: "\U0001f358",  # 🍘
    0xE33E: "\U0001f35a",  # 🍚
    0xE33F: "\U0001f35d",  # 🍝
    0xE340: "\U0001f35c",  # 🍜
    0xE341: "\U0001f35b",  # 🍛
    0xE342: "\U0001f359",  # 🍙
    0xE343: "\U0001f362",  # 🍢
    0xE344: "\U0001f363",  # 🍣
    0xE345: "\U0001f34e",  # 🍎
    0xE346: "\U0001f34a",  # 🍊
    0xE347: "\U0001f353",  # 🍓
    0xE348: "\U0001f349",  # 🍉
    0xE349: "\U0001f345",  # 🍅
    0xE34A: "\U0001f346",  # 🍆
    0xE34B: "\U0001f382",  # 🎂
    0xE34C: "\U0001f371",  # 🍱
    0xE34D: "\U0001f372",  # 🍲
    0xE401: "\U0001f625",  # 😥
    0xE402: "\U0001f60f",  # 😏
    0xE403: "\U0001f614",  # 😔
    0xE404: "\U0001f601",  # 😁
    0xE405: "\U0001f609",  # 😉
    0xE406: "\U0001f623",  # 😣
    0xE407: "\U0001f616",  # 😖
    0xE408: "\U0001f62a",  # 😪
    0xE409: "\U0001f61d",  # 😝
    0xE40A: "\U0001f60c",  # 😌
    0xE40B: "\U0001f628",  # 😨
    0xE40C: "\U0001f637",  # 😷
    0xE40D: "\U0001f633",  # 😳
    0xE40E: "\U0001f612",  # 😒
    0xE40F: "\U0001f630",  # 😰
    0xE410: "\U0001f632",  # 😲
    0xE411: "\U0001f62d",  # 😭
    0xE412: "\U0001f602",  # 😂
    0xE413: "\U0001f622",  # 😢
    0xE414: "\u263a\ufe0f",  # ☺️
    0xE415: "\U0001f604",  # 😄
    0xE416: "\U0001f621",  # 😡
    0xE417: "\U0001f61a",  # 😚
    0xE418: "\U0001f618",  # 😘
    0xE419: "\U0001f440",  # 👀
    0xE41A: "\U0001f443",  # 👃
    0xE41B: "\U0001f442",  # 👂
    0xE41C: "\U0001f444",  # 👄
    0xE41D: "\U0001f64f",  # 🙏
    0xE41E: "\U0001f44b",  # 👋
    0xE41F: "\U0001f44f",  # 👏
    0xE420: "\U0001f44c",  # 👌
    0xE421: "\U0001f44e",  # 👎
    0xE422: "\U0001f450",  # 👐
    0xE423: "\U0001f645",  # 🙅
    0xE424: "\U0001f646",  # 🙆
    0xE425: "\U0001f491",  # 💑
    0xE426: "\U0001f647",  # 🙇
    0xE427: "\U0001f64c",  # 🙌
    0xE428: "\U0001f46b",  # 👫
    0xE429: "\U0001f46f",  # 👯
    0xE42A: "\U0001f3c0",  # 🏀
    0xE42B: "\U0001f3c8",  # 🏈
    0xE42C: "\U0001f3b1",  # 🎱
    0xE42D: "\U0001f3ca",  # 🏊
    0xE42E: "\U0001f699",  # 🚙
    0xE42F: "\U0001f69a",  # 🚚
    0xE430: "\U0001f692",  # 🚒
    0xE431: "\U0001f691",  # 🚑
    0xE432: "\U0001f693",  # 🚓
    0xE433: "\U0001f3a2",  # 🎢
    0xE434: "\U0001f687",  # 🚇
    0xE435: "\U0001f684",  # 🚄
    0xE436: "\U0001f38d",  # 🎍
    0xE437: "\U0001f49d",  # 💝
    0xE438: "\U0001f38e",  # 🎎
    0xE439: "\U0001f393",  # 🎓
    0xE43A: "\U0001f392",  # 🎒
    0xE43B: "\U0001f38f",  # 🎏
    0xE43C: "\U0001f302",  # 🌂
    0xE43D: "\U0001f492",  # 💒
    0xE43E: "\U0001f30a",  # 🌊
    0xE43F: "\U0001f367",  # 🍧
    0xE440: "\U0001f387",  # 🎇
    0xE441: "\U0001f41a",  # 🐚
    0xE442: "\U0001f390",  # 🎐
    0xE443: "\U0001f300",  # 🌀
    0xE444: "\U0001f33e",  # 🌾
    0xE445: "\U0001f383",  # 🎃
    0xE446: "\U0001f391",  # 🎑
    0xE447: "\U0001f343",  # 🍃
    0xE448: "\U0001f385",  # 🎅
    0xE449: "\U0001f305",  # 🌅
    0xE44A: "\U0001f307",  # 🌇
    0xE44B: "\U0001f303",  # 🌃
    0xE44C: "\U0001f308",  # 🌈
    0xE501: "\U0001f3e9",  # 🏩
    0xE502: "\U0001f3a8",  # 🎨
    0xE503: "\U0001f3a9",  # 🎩
    0xE504: "\U0001f3ec",  # 🏬
    0xE505: "\U0001f3ef",  # 🏯
    0xE506: "\U0001f3f0",  # 🏰
    0xE507: "\U0001f3a6",  # 🎦
    0xE508: "\U0001f3ed",  # 🏭
    0xE509: "\U0001f5fc",  # 🗼
    0xE50B: "\U0001f1ef\U0001f1f5",  # 🇯🇵
    0xE50C: "\U0001f1fa\U0001f1f8",  # 🇺🇸
    0xE50D: "\U0001f1eb\U0001f1f7",  # 🇫🇷
    0xE50E: "\U0001f1e9\U0001f1ea",  # 🇩🇪
    0xE50F: "\U0001f1ee\U0001f1f9",  # 🇮🇹
    0xE510: "\U0001f1ec\U0001f1e7",  # 🇬🇧
    0xE511: "\U0001f1ea\U0001f1f8",  # 🇪🇸
    0xE512: "\U0001f1f7\U0001f1fa",  # 🇷🇺
    0xE513: "\U0001f1e8\U0001f1f3",  # 🇨🇳
    0xE514: "\U0001f1f0\U0001f1f7",  # 🇰🇷
    0xE515: "\U0001f471",  # 👱
    0xE516: "\U0001f472",  # 👲
    0xE517: "\U0001f473",  # 👳
    0xE518: "\U0001f474",  # 👴
    0xE519: "\U0001f475",  # 👵
    0xE51A: "\U0001f476",  # 👶
    0xE51B: "\U0001f477",  # 👷
    0xE51C: "\U0001f478",  # 👸
    0xE51D: "\U0001f5fd",  # 🗽
    0xE51E: "\U0001f482",  # 💂
    0xE51F: "\U0001f483",  # 💃
    0xE520: "\U0001f42c",  # 🐬
    0xE521: "\U0001f426",  # 🐦
    0xE522: "\U0001f420",  # 🐠
    0xE523: "\U0001f424",  # 🐤
    0xE524: "\U0001f439",  # 🐹
    0xE525: "\U0001f41b",  # 🐛
    0xE526: "\U0001f418",  # 🐘
    0xE527: "\U0001f428",  # 🐨
    0xE528: "\U0001f412",  # 🐒
    0xE529: "\U0001f411",  # 🐑
    0xE52A: "\U0001f43a",  # 🐺
    0xE52B: "\U0001f42e",  # 🐮
    0xE52C: "\U0001f430",  # 🐰
    0xE52D: "\U0001f40d",  # 🐍
    0xE52E: "\U0001f414",  # 🐔
    0xE52F: "\U0001f417",  # 🐗
    0xE530: "\U0001f42b",  # 🐫
    0xE531: "\U0001f438",  # 🐸
    0xE532: "\U0001f170\ufe0f",  # 🅰️
    0xE533: "\U0001f171\ufe0f",  # 🅱️
    0xE534: "\U0001f18e",  # 🆎
    0xE535: "\U0001f17e\ufe0f",  # 🅾️
    0xE536: "\U0001f463",  # 👣
    0xE537: "\u2122\ufe0f",  # ™️
}


_SOFTBANK_RE = re.compile(r"[\ue001-\ue537]")


def convert(text: str) -> str:
    """Replace SoftBank private-use emoji in text; anything else is left as it is."""
    if text.isascii() or _SOFTBANK_RE.search(text) is None:
        return text
    return text.translate(SOFTBANK_TO_UNICODE)


# Keys whose values point at files or URLs: the archive folders keep the original characters (a group
# called "Trip \ue11c" lives in Groups/Trip \ue11c/), so converting them would break every media URL.
_UNTOUCHED_KEY_SUFFIXES = ("path", "url", "dir", "folder")


def convert_obj(obj):
    """convert() applied to every string inside a JSON-like structure (dicts, lists, tuples), except
    the values of keys that name files, folders or URLs."""
    if isinstance(obj, str):
        return convert(obj)
    if isinstance(obj, dict):
        changed = False
        out = {}
        for key, value in obj.items():
            if isinstance(key, str) and key.lower().endswith(_UNTOUCHED_KEY_SUFFIXES):
                new_value = value
            else:
                new_value = convert_obj(value)
                if new_value is not value:
                    changed = True
            out[key] = new_value
        return out if changed else obj
    if isinstance(obj, (list, tuple)):
        changed = False
        out_list = []
        for value in obj:
            new_value = convert_obj(value)
            if new_value is not value:
                changed = True
            out_list.append(new_value)
        return out_list if changed else obj
    return obj


class SoftbankEmojiJSONProvider(DefaultJSONProvider):  # ty: ignore[unsupported-base]
    """Flask JSON provider: every API response with SoftBank emoji converted to Unicode."""

    def dumps(self, obj, **kwargs):
        return super().dumps(convert_obj(obj), **kwargs)
