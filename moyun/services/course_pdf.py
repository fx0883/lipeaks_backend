import html
import logging
import os
import textwrap
from pathlib import Path

from django.conf import settings
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

_PAGE_SIZES = {
    "letter": (1275, 1650),
    "a4": (1240, 1754),
}

_FONT_CANDIDATES_ZH_SC: list[tuple[str, int]] = [
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 6),  # Songti SC Regular (full SC+TC glyphs)
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 4),  # STSong Regular
    ("/System/Library/Fonts/STHeiti Medium.ttc", 1),       # Heiti SC Medium
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0),
    ("/System/Library/Fonts/STHeiti Light.ttc", 1),
]
_FONT_CANDIDATES_ZH_TC: list[tuple[str, int]] = [
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 7),  # Songti TC Regular (full Traditional glyphs!)
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 2),  # Songti TC Bold
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),       # Heiti TC Medium
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 4),  # STSong Regular
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0),
]
_FONT_CANDIDATES_ZH = [p for p, _ in _FONT_CANDIDATES_ZH_SC]
_FONT_CANDIDATES_LATIN = [
    "/System/Library/Fonts/Supplemental/Georgia.ttf",
    "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]

_DISCLAIMER = (
    "Independent curriculum aligned with China's public GF0025-2021 standard (HSK 3.0-Aligned). "
    "CTI's 2025 exam syllabus adjusts lower-band word counts (e.g., Level 1: 300 vs 500). "
    "Not affiliated with or endorsed by CTI."
)

# Verified Traditional stroke counts from public/data/hanzi-writer/*.json (all published + HSK 2/3 chars)
_HANT_STROKE_COUNTS: dict[str, int] = {
    "見": 7, "對": 14, "麼": 14, "習": 11, "漢": 14, "國": 11, "歲": 13, "媽": 13, "沒": 7, "點": 17,
    "書": 10, "飯": 12, "裡": 12, "個": 10, "買": 12, "飛": 9, "從": 11, "車": 7, "氣": 10, "風": 9,
    "電": 13, "聽": 22, "會": 13, "幫": 17, "過": 12, "遊": 12, "頭": 16, "藥": 19, "練": 15, "護": 21,
    "週": 11, "禮": 17, "燈": 16, "帶": 11, "換": 12, "辦": 16, "計": 9, "紅": 9, "適": 14, "運": 12,
    "慣": 14, "騎": 18, "讓": 24, "畫": 12, "網": 14, "圖": 14, "館": 16, "飽": 13, "節": 13, "餃": 14,
    "關": 19, "討": 10, "績": 17, "實": 14, "決": 7, "證": 19, "約": 9, "環": 17, "豐": 18, "達": 12,
    "讀": 22,
    # HSK 3 Batch 2 (L7-L12)
    "議": 20, "責": 11, "總": 17, "專": 11, "資": 13, "職": 18, "價": 15, "費": 12, "紀": 9, "線": 15,
    "鐵": 21, "傷": 13, "養": 15, "評": 12,
    # HSK 4 Batch 1 (L1-L6)
    "論": 15, "業": 13, "閱": 15, "傳": 13, "夢": 14, "內": 4, "醫": 18, "規": 11,
    # HSK 4 Batch 2 (L7-L12)
    "義": 13, "權": 22, "誠": 13, "維": 14, "訪": 11, "設": 11, "細": 11, "測": 12, "減": 12,
    # HSK 4 Batch 3 (L13-L18)
    "財": 10, "購": 17, "號": 13, "郵": 10, "遞": 13, "碼": 15, "統": 12, "訂": 9, "輪": 15, "懷": 19,
    # HSK 4 Batch 4 (L19-L24)
    "掃": 11, "葉": 13, "鐘": 20, "畢": 10, "獎": 15, "優": 17, "簡": 18, "鏡": 19,
    # HSK 4 Batch 5 (L25-L30)
    "傘": 12, "圍": 12, "襪": 19, "鹹": 20, "鹽": 24, "標": 15, "術": 11, "針": 10, "閃": 10, "陸": 10,
    # HSK 3 Batch 3 (L13-L18)
    "褲": 15, "橋": 16, "廣": 15, "隊": 11, "劇": 15, "銀": 14, "長": 8,
    # HSK 3 Batch 4 (L19-L24)
    "區": 11, "農": 13, "陽": 11, "種": 14, "臺": 14, "觀": 25, "導": 15, "錄": 16,
    "廠": 15, "創": 12, "備": 12, "鄉": 11, "團": 14, "結": 12,
    # HSK 3 Batch 5 (L25-L30)
    "藝": 19, "龍": 16, "湯": 12, "東": 8, "課": 15, "慶": 15, "勝": 12,
    # HSK 2 Batch 4 (L19-L24)
    "場": 12, "雲": 12, "詞": 12, "雞": 18, "報": 12, "紙": 10, "聞": 14,
    # HSK 2 Batch 5 (L25-L30)
    "務": 11, "顧": 21, "體": 23, "園": 13, "順": 12, "滿": 14,
    # HSK 1 Batch A+B (L16-L25)
    "門": 8, "認": 14, "機": 16, "腦": 13, "爺": 12, "馬": 10, "時": 10, "開": 12, "記": 10,
    # HSK 3 Batch C + HSK 4 Batch D (L31-L35)
    "幣": 14, "負": 9, "濟": 17, "緊": 14, "聯": 17, "堅": 11, "親": 16, "強": 11,
    "銷": 15, "穩": 19, "徹": 15, "構": 14, "縮": 17, "詩": 13, "釋": 20,
    "鬥": 10, "奮": 16, "敗": 11, "圓": 13,
}

# Context-safe multi-character phrase mappings (longest matched first, deduplicated)
_COMMON_HANS_TO_HANT_PHRASES: dict[str, str] = {
    "干净": "乾淨", "以后": "以後", "后面": "後面", "里面": "裡面", "对面": "對面",
    "头发": "頭髮", "发现": "發現", "出发": "出發", "发达": "發達", "发短信": "發短信",
    "发电": "發電", "发生": "發生", "面条": "麵條", "方便面": "方便麵", "钟头": "鐘頭",
    "分钟": "分鐘", "一只": "一隻", "阳台": "陽臺", "台湾": "臺灣", "放松": "放鬆",
    "轻松": "輕鬆", "没有": "沒有", "没关系": "沒關係", "为什么": "為什麼", "因为": "因為",
    "准备": "準備", "练习": "練習", "复习": "複習", "电脑": "電腦", "电影": "電影",
    "电话": "電話", "地铁": "地鐵", "银行": "銀行", "飞机": "飛機", "谢谢": "謝謝",
    "对不起": "對不起", "不客气": "不客氣", "汉语": "漢語", "学习": "學習", "喜欢": "喜歡",
    "听音乐": "聽音樂", "体育场": "體育場", "骑车": "騎車", "颜色": "顏色", "合适": "合適",
    "习惯": "習慣", "越来越": "越來越", "参观": "參觀", "节目": "節目", "感觉": "感覺",
    "办公室": "辦公室", "经理": "經理", "计划": "計劃", "洗衣机": "洗衣機", "饭馆": "飯館",
    "菜单": "菜單", "饺子": "餃子", "节日": "節日", "春节": "春節", "过年": "過年",
    "晚会": "晚會", "干杯": "乾杯", "网站": "網站", "图片": "圖片", "信号": "信號",
    "帮助": "幫助", "关心": "關心", "办法": "辦法", "意见": "意見", "感谢": "感謝",
    "讨论": "討論", "成绩": "成績", "机会": "機會", "实现": "實現", "气候": "氣候",
    "天气": "天氣", "刮风": "颳風", "周末": "週末", "下周": "下週", "上周": "上週",
    "周年": "週年", "原来": "原來", "起来": "起來", "回来": "回來", "后来": "後來",
    "前面": "前面", "上面": "上面", "下面": "下面", "外面": "外面", "这里": "這裡",
    "那里": "那裡", "哪里": "哪裡", "家里": "家裡", "心里": "心裡", "嘴里": "嘴裡",
    "干活": "幹活", "只是": "只是", "只有": "只有", "只要": "只要", "发烧": "發燒",
    "发音": "發音", "地铁站": "地鐵站", "打招呼": "打招呼", "一小时": "一小時", "小时": "小時",
    "旅游": "旅遊", "游泳": "游泳", "游记": "遊記", "导游": "導遊", "卧钩": "臥鉤",
    "竖弯钩": "豎彎鉤", "横折钩": "橫折鉤", "竖钩": "豎鉤", "然后": "然後", "最后": "最後",
    "先后": "先後", "前后": "前後", "随后": "隨後", "往后": "往後", "而后": "而後",
    "先横后竖": "先橫後豎", "先撇后捺": "先撇後捺", "先外后内": "先外後內", "先里头后封口": "先裡頭後封口", "后鼻音": "後鼻音",
    "前鼻音": "前鼻音", "后舌": "後舌", "背后": "背後", "饭后": "飯後", "下课后": "下課後",
    "之后": "之後", "今后": "今後", "午后": "午後", "先中间后两边": "先中間後兩邊", "周围": "周圍",
    "只好": "只好", "方面": "方面", "屋里": "屋裡", "手里": "手裡", "书架里": "書架裡",
    "公里": "公里", "复杂": "複雜", "恢复": "恢復", "重复": "重複", "复印": "複印",
    "面前": "面前", "面对": "面對", "面积": "面積", "平台": "平臺", "舞台": "舞臺",
    "干燥": "乾燥", "干脆": "乾脆",
    # HSK 3 Batch 2 polysemous-char safe phrases
    "发送": "發送", "发表": "發表", "发展": "發展", "发言": "發言", "行李": "行李",
    "旅行社": "旅行社", "全面": "全面", "表面": "表面", "邮件": "郵件", "电子邮件": "電子郵件",
    "互联网": "互聯網", "发过去": "發過去", "打开后": "打開後",
    # HSK 4 Batch 1 polysemous-char safe phrases
    "见面": "見面", "两周": "兩週", "睡着": "睡著", "调整": "調整", "锻炼": "鍛鍊",
    "规律": "規律", "医学": "醫學", "缓解": "緩解", "论文": "論文", "阅读": "閱讀",
    "传统": "傳統", "经典": "經典", "统计": "統計", "结论": "結論", "原则": "原則",
    "怀疑": "懷疑", "参考": "參考", "行业": "行業", "形势": "形勢", "推迟": "推遲",
    "熟练": "熟練", "冷静": "冷靜", "聚会": "聚會", "梦想": "夢想", "亲密": "親密",
    "电动车": "電動車", "质量": "質量", "投资": "投資", "期间": "期間", "以内": "以內",
    # HSK 4 Batch 2 polysemous-char safe phrases
    "采访": "採訪", "辩论": "辯論", "演讲": "演講", "反映": "反映", "维护": "維護",
    "权利": "權利", "义务": "義務", "诚实": "誠實", "严格": "嚴格", "距离": "距離",
    "舒适": "舒適", "热闹": "熱鬧", "位于": "位於", "细节": "細節", "风格": "風格",
    "图案": "圖案", "测量": "測量", "测试": "測試", "数据": "數據", "减少": "減少",
    "节省": "節省", "积累": "積累", "收获": "收穫", "培养": "培養", "挑战": "挑戰",
    "独立": "獨立", "未来": "未來", "在于": "在於", "导致": "導致", "关于": "關於",
    "对于": "對於", "于是": "於是", "总之": "總之",
    # HSK 4 Batch 3 polysemous-char safe phrases (distinguishing 複製/回覆/聯繫/系統/發票/發紅包/夥伴)
    "复制": "複製", "回复": "回覆", "联系": "聯繫", "系统": "系統", "发票": "發票",
    "发红包": "發紅包", "红包": "紅包", "伙伴": "夥伴", "下载": "下載", "登录": "登錄",
    "准时": "準時", "暖气": "暖氣", "潮湿": "潮濕", "风俗": "風俗", "高铁": "高鐵",
    "列车": "列車", "预订": "預訂", "轮船": "輪船", "堵车": "堵車", "晚点": "晚點",
    "购买": "購買", "特价": "特價", "免费": "免費", "产品": "產品", "降价": "降價",
    "财富": "財富", "快递": "快遞", "邮局": "郵局", "号码": "號碼", "维修": "維修",
    "充电器": "充電器", "的确": "的確", "几乎": "幾乎", "难免": "難免", "从此": "從此",
    "来得及": "來得及", "来不及": "來不及", "一般来说": "一般來說", "并不是": "並不是", "万一": "萬一",
    # HSK 4 Batch 4 polysemous-char safe phrases (distinguishing 窗臺/日曆/簡歷/試卷/面試/發試卷/發簡歷)
    "窗台": "窗臺", "日历": "日曆", "简历": "簡歷", "试卷": "試卷", "面试": "面試",
    "发试卷": "發試卷", "发简历": "發簡歷", "发消息": "發消息", "家务": "家務", "打扫": "打掃", "海鲜": "海鮮",
    "矿泉水": "礦泉水", "茶叶": "茶葉", "操场": "操場", "闹钟": "鬧鐘", "奖学金": "獎學金",
    "语法": "語法", "毕业": "畢業", "申请": "申請", "秘书": "秘書", "优秀": "優秀",
    "婚礼": "婚禮", "鲜花": "鮮花", "气球": "氣球", "童话": "童話", "眼镜": "眼鏡",
    "随手": "隨手", "离不开": "離不開", "不要紧": "不要緊", "说不定": "說不定", "或许": "或許",
    "没想到": "沒想到", "陆续": "陸續", "称赞": "稱讚", "圆满": "圓滿", "表扬": "表揚",
    "担任": "擔任", "承认": "承認",
    # HSK 4 Batch 5 polysemous-char safe phrases (distinguishing 松樹/標誌/儘快/盡力/太鹹/發燒/動畫片)
    "松树": "松樹", "标志": "標誌", "尽快": "儘快", "尽力": "盡力",
    "太咸": "太鹹", "很咸": "很鹹", "有点咸": "有點鹹", "咸味": "鹹味", "咸菜": "鹹菜",
    "动画片": "動畫片", "模特儿": "模特兒", "窗户": "窗戶", "围巾": "圍巾", "袜子": "襪子",
    "镜子": "鏡子", "楼梯": "樓梯", "电梯": "電梯", "装修": "裝修", "电灯": "電燈",
    "黄瓜": "黃瓜", "开水": "開水", "耳机": "耳機", "灯光": "燈光", "体检": "體檢",
    "打针": "打針", "护士": "護士", "手术": "手術", "药物": "藥物", "轮椅": "輪椅",
    "减肥": "減肥", "风景": "風景", "陆地": "陸地", "树叶": "樹葉", "树林": "樹林",
    "果实": "果實", "闪电": "閃電", "即将": "即將", "看来": "看來", "针对": "針對",
    "纷纷": "紛紛", "凉快": "涼快",
    # HSK 3 Batch 3 polysemous-char safe phrases (keep 划船 unchanged, 反复->反覆, 乐队->樂隊 vs 可乐->可樂)
    "划船": "划船", "乐队": "樂隊", "可乐": "可樂", "话剧": "話劇", "剧场": "劇場",
    "京剧": "京劇", "演唱会": "演唱會", "广播": "廣播", "收音机": "收音機", "卫生间": "衛生間",
    "实验室": "實驗室", "大使馆": "大使館", "邮票": "郵票", "邮箱": "郵箱", "长城": "長城",
    "银牌": "銀牌", "机器": "機器", "衬衫": "襯衫", "短裤": "短褲", "凉水": "涼水",
    "教练": "教練", "选手": "選手", "跳远": "跳遠", "反复": "反覆", "连续": "連續",
    "实际上": "實際上", "据说": "據說",
    # HSK 3 Batch 4 polysemous-char safe phrases (distinguishing 理髮/發明/電視臺/種子/結婚/團結/進一步)
    "理发": "理髮", "发明": "發明", "电视台": "電視臺", "电视剧": "電視劇",
    "导演": "導演", "演员": "演員", "记者": "記者", "观众": "觀眾",
    "直播": "直播", "录音": "錄音", "农村": "農村", "农民": "農民",
    "种子": "種子", "苹果": "蘋果", "阳光": "陽光", "沙子": "沙子",
    "城市": "城市", "警察": "警察", "交警": "交警", "保安": "保安",
    "海关": "海關", "证件": "證件", "高速公路": "高速公路", "危险": "危險",
    "房屋": "房屋", "房租": "房租", "玩具": "玩具", "牌子": "牌子",
    "做客": "做客", "工厂": "工廠", "工程师": "工程師", "设备": "設備",
    "科技": "科技", "设计": "設計", "作品": "作品", "创业": "創業",
    "志愿者": "志願者", "爱心": "愛心", "团结": "團結", "握手": "握手",
    "老百姓": "老百姓", "家乡": "家鄉", "结婚": "結婚", "退休": "退休",
    "及时": "及時", "任何": "任何", "充满": "充滿", "更加": "更加",
    "根本": "根本", "恐怕": "恐怕", "曾经": "曾經", "显然": "顯然",
    "仍然": "仍然", "进一步": "進一步", "互相": "互相", "相互": "相互",
    "赶紧": "趕緊", "赶快": "趕快",
    # HSK 3 Batch 5 polysemous-char & core-vocab safe phrases
    "美术": "美術", "图画": "圖畫", "艺术": "藝術", "文学": "文學", "武术": "武術",
    "山水画": "山水畫", "红酒": "紅酒", "东部": "東部", "人类": "人類", "时代": "時代",
    "世纪": "世紀", "课程": "課程", "班级": "班級", "听力": "聽力", "预习": "預習",
    "题目": "題目", "庆祝": "慶祝", "胜利": "勝利", "决赛": "決賽", "愿望": "願望",
    "国庆": "國慶", "显得": "顯得", "亲自": "親自", "专门": "專門", "将近": "將近",
    "主动": "主動", "确实": "確實", "绝对": "絕對",
    # HSK 2 Batch 4 (L19-L24) polysemous-char & core-vocab safe phrases
    "手表": "手錶", "多云": "多雲", "阴天": "陰天", "停车场": "停車場",
    "词典": "詞典", "笔记本": "筆記本", "生词": "生詞", "报纸": "報紙",
    "新闻": "新聞", "笑话": "笑話", "动物园": "動物園", "海边": "海邊",
    "湖边": "湖邊", "里边": "裡邊", "外边": "外邊", "前边": "前邊",
    "后边": "後邊", "热情": "熱情", "随时": "隨時", "随便": "隨便",
    "到处": "到處", "不过": "不過", "公交车": "公交車", "出租车": "出租車",
    "司机": "司機", "校园": "校園", "鸡蛋": "雞蛋", "相机": "相機",
    "小说": "小說", "刚刚": "剛剛", "变得": "變得", "这段": "這段",
    "公园里": "公園裡", "一只小猫": "一隻小貓", "一只小狗": "一隻小狗",
    "一只鸡": "一隻雞", "写这篇": "寫這篇", "这本小说": "這本小說",
    "那本小说": "那本小說", "那只": "那隻", "这只": "這隻", "后天": "後天",
    # HSK 2 Batch 5 (L25-L30) polysemous-char & core-vocab safe phrases
    "自行车": "自行車", "银行卡": "銀行卡", "顾客": "顧客", "服务": "服務",
    "体育馆": "體育館", "球场": "球場", "球队": "球隊", "队长": "隊長",
    "网球": "網球", "活动": "活動", "药店": "藥店", "药片": "藥片",
    "药水": "藥水", "中医": "中醫", "西医": "西醫", "花园": "花園",
    "画家": "畫家", "音乐会": "音樂會", "留学生": "留學生", "校长": "校長",
    "教师": "教師", "班长": "班長", "课堂": "課堂", "普通话": "普通話",
    "计算机": "計算機", "游客": "遊客", "国际": "國際", "科学": "科學",
    "一路顺风": "一路順風", "接着": "接著", "同时": "同時", "同样": "同樣",
    "平时": "平時", "经过": "經過", "永远": "永遠", "满是": "滿是",
    "满满": "滿滿", "试一试": "試一試",
}

# Unambiguous single-character Simplified -> Traditional map (deduplicated).
# Polysemous characters (干/发/后/面/里/松/台/只/周/划/复) are intentionally omitted here
# and handled via phrase map or per-lesson vocab context.
_COMMON_HANS_TO_HANT_CHARS: dict[str, str] = {
    "一": "一", "这": "這", "个": "個", "们": "們", "吗": "嗎", "么": "麼", "说": "說", "话": "話",
    "请": "請", "谢": "謝", "对": "對", "没": "沒", "关": "關", "见": "見", "几": "幾", "岁": "歲",
    "点": "點", "书": "書", "饭": "飯", "买": "買", "飞": "飛", "从": "從", "车": "車", "气": "氣",
    "风": "風", "电": "電", "听": "聽", "会": "會", "帮": "幫", "过": "過", "游": "遊", "头": "頭",
    "药": "藥", "练": "練", "护": "護", "礼": "禮", "灯": "燈", "带": "帶", "换": "換", "办": "辦",
    "计": "計", "红": "紅", "适": "適", "运": "運", "惯": "慣", "骑": "騎", "让": "讓", "画": "畫",
    "汉": "漢", "语": "語", "国": "國", "学": "學", "习": "習", "时": "時", "间": "間", "觉": "覺",
    "欢": "歡", "乐": "樂", "经": "經", "验": "驗", "错": "錯", "题": "題", "问": "問", "节": "節",
    "观": "觀", "参": "參", "艺": "藝", "术": "術", "现": "現", "动": "動", "场": "場", "蓝": "藍",
    "颜": "顏", "样": "樣", "条": "條", "离": "離", "远": "遠", "铁": "鐵", "银": "銀", "东": "東",
    "边": "邊", "进": "進", "务": "務", "净": "淨", "机": "機", "刚": "剛", "须": "須", "决": "決",
    "议": "議", "联": "聯", "邮": "郵", "脑": "腦", "网": "網", "码": "碼", "载": "載", "传": "傳",
    "统": "統", "庆": "慶", "热": "熱", "饺": "餃", "饼": "餅", "树": "樹", "鸟": "鳥", "鱼": "魚",
    "鸡": "雞", "爱": "愛", "给": "給", "选": "選", "择": "擇", "较": "較", "满": "滿", "实": "實",
    "际": "際", "简": "簡", "单": "單", "难": "難", "结": "結", "构": "構", "补": "補", "词": "詞",
    "声": "聲", "调": "調", "韵": "韻", "笔": "筆", "顺": "順", "写": "寫", "读": "讀", "测": "測",
    "虽": "雖", "为": "為", "坏": "壞", "丢": "丟", "扫": "掃", "担": "擔", "紧": "緊", "医": "醫",
    "检": "檢", "顾": "顧", "应": "應", "该": "該", "准": "準", "备": "備", "馆": "館", "签": "簽",
    "证": "證", "预": "預", "订": "訂", "钥": "鑰", "厨": "廚", "厅": "廳", "阳": "陽", "邻": "鄰",
    "妈": "媽", "爷": "爺", "师": "師", "兴": "興", "块": "塊", "卧": "臥", "弯": "彎", "竖": "豎",
    "钩": "鉤", "钱": "錢", "贵": "貴", "骂": "罵", "马": "馬", "鹅": "鵝", "业": "業", "两": "兩",
    "丰": "豐", "饱": "飽", "图": "圖", "讨": "討", "绩": "績", "处": "處", "称": "稱", "够": "夠",
    "导": "導", "态": "態", "报": "報", "显": "顯", "标": "標", "桥": "橋", "汇": "匯", "温": "溫",
    "级": "級", "线": "線", "组": "組", "终": "終", "绍": "紹", "维": "維", "绿": "綠", "聪": "聰",
    "脚": "腳", "脸": "臉", "营": "營", "装": "裝", "裤": "褲", "规": "規", "视": "視", "认": "認",
    "识": "識", "诉": "訴", "译": "譯", "试": "試", "详": "詳", "误": "誤", "课": "課", "谁": "誰", "杰": "傑",
    "谈": "談", "谨": "謹", "贝": "貝", "负": "負", "贡": "貢", "财": "財", "责": "責", "贤": "賢",
    "质": "質", "购": "購", "费": "費", "贺": "賀", "资": "資", "赏": "賞", "赢": "贏", "赶": "趕",
    "跃": "躍", "轻": "輕", "辅": "輔", "辆": "輛", "辈": "輩", "输": "輸", "达": "達", "迁": "遷",
    "迈": "邁", "迎": "迎", "返": "返", "还": "還", "违": "違", "连": "連", "迟": "遲", "遗": "遺",
    "郑": "鄭", "采": "採", "释": "釋", "钟": "鐘", "钢": "鋼", "键": "鍵", "镇": "鎮", "镜": "鏡",
    "长": "長", "门": "門", "闭": "閉", "闲": "閒", "闻": "聞", "阅": "閱", "队": "隊", "阶": "階",
    "陆": "陸", "陈": "陳", "险": "險", "随": "隨", "隐": "隱", "双": "雙", "杂": "雜", "静": "靜",
    "响": "響", "页": "頁", "顶": "頂", "项": "項", "顽": "頑", "顿": "頓", "领": "領", "颇": "頗",
    "颈": "頸", "频": "頻", "颗": "顆", "额": "額", "愿": "願", "颠": "顛", "类": "類", "饮": "飲",
    "饿": "餓", "驾": "駕", "骗": "騙", "骚": "騷", "鲜": "鮮", "鸣": "鳴", "鸭": "鴨", "鹤": "鶴",
    "麦": "麥", "黄": "黃", "齐": "齊", "齿": "齒", "龙": "龍", "来": "來", "凉": "涼", "别": "別",
    "号": "號", "园": "園", "专": "專", "丝": "絲", "严": "嚴", "丧": "喪", "义": "義", "乌": "烏",
    "乔": "喬", "乡": "鄉", "乱": "亂", "争": "爭", "亏": "虧", "云": "雲", "亚": "亞", "亲": "親",
    "亿": "億", "仅": "僅", "仆": "僕", "仓": "倉", "仪": "儀", "价": "價", "众": "眾", "优": "優",
    "伙": "夥", "伞": "傘", "伟": "偉", "伤": "傷", "伦": "倫", "伪": "偽", "脏": "髒", "体": "體",
    "余": "餘", "佣": "傭", "侠": "俠", "侧": "側", "债": "債", "倾": "傾", "儿": "兒", "兑": "兌",
    "党": "黨", "兰": "蘭", "兹": "茲", "养": "養", "兽": "獸", "内": "內", "冈": "岡", "册": "冊",
    "军": "軍", "农": "農", "冲": "衝", "况": "況", "冻": "凍", "减": "減", "凤": "鳳", "凭": "憑",
    "凯": "凱", "击": "擊", "刘": "劉", "则": "則", "创": "創", "删": "刪", "剂": "劑", "剧": "劇",
    "劝": "勸", "励": "勵", "劲": "勁", "劳": "勞", "势": "勢", "区": "區", "华": "華", "协": "協",
    "卖": "賣", "卢": "盧", "卫": "衛", "卷": "捲", "厌": "厭", "县": "縣", "变": "變", "叠": "疊",
    "叶": "葉", "叹": "嘆", "吓": "嚇", "哑": "啞", "啸": "嘯", "喷": "噴", "圆": "圓", "圈": "圈",
    "圣": "聖", "坛": "壇", "坚": "堅", "坝": "壩", "垫": "墊", "墙": "牆", "壮": "壯", "壶": "壺",
    "夹": "夾", "夺": "奪", "奋": "奮", "奖": "獎", "奥": "奧", "妆": "妝", "妇": "婦", "娇": "嬌",
    "孙": "孫", "宁": "寧", "宝": "寶", "宠": "寵", "审": "審", "宪": "憲", "宫": "宮", "宽": "寬",
    "宾": "賓", "寻": "尋", "寿": "壽", "将": "將", "尔": "爾", "尘": "塵", "尝": "嚐", "层": "層",
    "岗": "崗", "岛": "島", "岭": "嶺", "岳": "嶽", "币": "幣", "帅": "帥", "帐": "帳", "帜": "幟",
    "帧": "幀", "广": "廣", "庄": "莊", "庐": "廬", "库": "庫", "废": "廢", "开": "開", "异": "異",
    "弃": "棄", "张": "張", "弥": "彌", "弹": "彈", "归": "歸", "当": "當", "录": "錄", "彻": "徹",
    "径": "徑", "忆": "憶", "忧": "憂", "怀": "懷", "怜": "憐", "总": "總", "恋": "戀", "恒": "恆",
    "恶": "惡", "恼": "惱", "悬": "懸", "惊": "驚", "惩": "懲", "惨": "慘", "惭": "慚", "惧": "懼",
    "战": "戰", "户": "戶", "扑": "撲", "执": "執", "扩": "擴", "扬": "揚", "扰": "擾", "抚": "撫",
    "抢": "搶", "拟": "擬", "拥": "擁", "拦": "攔", "拧": "擰", "拨": "撥", "挂": "掛", "挡": "擋",
    "挣": "掙", "挤": "擠", "挥": "揮", "损": "損", "捡": "撿", "据": "據", "捷": "捷", "排": "排",
    "掠": "掠", "提": "提", "插": "插", "摇": "搖", "摄": "攝", "摆": "擺", "摊": "攤", "撑": "撐",
    "撤": "撤", "敌": "敵", "数": "數", "斋": "齋", "断": "斷", "无": "無", "旧": "舊", "昼": "晝",
    "晋": "晉", "晒": "曬", "晕": "暈", "暂": "暫", "旷": "曠", "杀": "殺", "权": "權", "杨": "楊",
    "极": "極", "枢": "樞", "枣": "棗", "枪": "槍", "枫": "楓", "柜": "櫃", "栏": "欄", "栋": "棟",
    "核": "核", "档": "檔", "桨": "槳", "梦": "夢", "楼": "樓", "横": "橫", "樱": "櫻", "欧": "歐",
    "残": "殘", "毕": "畢", "氢": "氫", "污": "汙", "汤": "湯", "沉": "沈", "泽": "澤", "洁": "潔",
    "洒": "灑", "浅": "淺", "浇": "澆", "济": "濟", "浑": "渾", "浓": "濃", "涛": "濤", "涨": "漲",
    "淀": "澱", "涂": "塗", "润": "潤", "涩": "澀", "涌": "湧", "渊": "淵", "渐": "漸", "渔": "漁",
    "湿": "濕", "湾": "灣", "灭": "滅", "灵": "靈", "灶": "竈", "灾": "災", "灿": "燦", "炼": "煉",
    "烦": "煩", "烧": "燒", "烫": "燙", "煮": "煮", "焰": "焰", "牵": "牽", "牺": "犧", "犹": "猶",
    "狮": "獅", "独": "獨", "狭": "狹", "狼": "狼", "猪": "豬", "猫": "貓", "猎": "獵", "献": "獻",
    "玛": "瑪", "环": "環", "玺": "璽", "琼": "瓊", "留": "留", "疯": "瘋", "症": "症", "痒": "癢",
    "瘦": "瘦", "盐": "鹽", "监": "監", "盖": "蓋", "盘": "盤", "眯": "瞇", "睁": "睜", "瞧": "瞧",
    "矫": "矯", "矿": "礦", "砂": "砂", "砖": "磚", "研": "研", "确": "確", "祈": "祈", "祸": "禍",
    "种": "種", "积": "積", "稳": "穩", "稻": "稻", "穷": "窮", "窑": "窯", "窗": "窗", "竞": "競",
    "筑": "築", "筛": "篩", "筹": "籌", "篮": "籃", "粉": "粉", "粮": "糧", "精": "精", "系": "系",
    "纠": "糾", "纤": "纖", "约": "約", "纪": "紀", "纯": "純", "纲": "綱", "纳": "納", "纵": "縱",
    "纷": "紛", "纸": "紙", "纹": "紋", "纺": "紡", "细": "細", "织": "織", "绊": "絆", "绑": "綁",
    "绒": "絨", "绘": "繪", "绝": "絕", "继": "繼", "绪": "緒", "续": "續", "绳": "繩", "绵": "綿",
    "综": "綜", "缓": "緩", "编": "編", "缘": "緣", "缠": "纏", "缩": "縮", "缺": "缺", "罗": "羅",
    "罚": "罰", "罢": "罷", "翘": "翹", "耸": "聳", "职": "職", "肃": "肅", "肿": "腫", "肠": "腸",
    "肤": "膚", "肾": "腎", "胀": "脹", "胁": "脅", "胜": "勝", "脱": "脫", "腊": "臘", "腐": "腐",
    "腰": "腰", "腾": "騰", "舰": "艦", "芦": "蘆", "苏": "蘇", "苹": "蘋", "范": "範", "茶": "茶",
    "荒": "荒", "荡": "蕩", "荣": "榮", "莲": "蓮", "获": "獲", "莱": "萊", "萨": "薩", "葱": "蔥",
    "蒙": "蒙", "蔬": "蔬", "藏": "藏", "虾": "蝦", "蚁": "蟻", "蚕": "蠶", "蚀": "蝕", "蝉": "蟬",
    "蝇": "蠅", "表": "表", "衬": "襯", "袜": "襪", "览": "覽", "誉": "譽", "讲": "講", "讳": "諱",
    "许": "許", "论": "論", "讽": "諷", "设": "設", "评": "評", "诗": "詩", "诚": "誠", "诞": "誕",
    "询": "詢", "诱": "誘", "谅": "諒", "谊": "誼", "谋": "謀", "谓": "謂", "谎": "謊", "象": "象",
    "贞": "貞", "败": "敗", "账": "帳", "货": "貨", "贩": "販", "贪": "貪", "贫": "貧", "贯": "貫",
    "贱": "賤", "贴": "貼", "贷": "貸", "贸": "貿", "贼": "賊", "赔": "賠", "赖": "賴", "赚": "賺",
    "赛": "賽", "赞": "讚", "起": "起", "趣": "趣", "足": "足", "轨": "軌", "转": "轉", "轮": "輪",
    "软": "軟", "辑": "輯", "辩": "辯", "辽": "遼", "逊": "遜", "递": "遞", "逻": "邏", "酿": "釀",
    "酱": "醬", "钙": "鈣", "钦": "欽", "铅": "鉛", "链": "鏈", "销": "銷", "锁": "鎖", "锅": "鍋",
    "锦": "錦", "闪": "閃", "闯": "闖", "闷": "悶", "闹": "鬧", "阀": "閥", "阁": "閣", "阴": "陰",
    "阵": "陣", "隶": "隸", "雾": "霧", "颁": "頒", "颂": "頌", "飘": "飄", "饰": "飾", "首": "首",
    "驱": "驅", "驶": "駛", "驻": "駐", "骨": "骨", "鲁": "魯", "鹰": "鷹", "龄": "齡", "龟": "龜",
    "事": "事", "二": "二", "于": "於", "产": "產", "亩": "畝", "仔": "仔", "侨": "僑", "俩": "倆",
    "历": "歷", "厉": "厲", "压": "壓", "厕": "廁", "厢": "廂", "启": "啟", "吴": "吳", "员": "員",
    "哗": "嘩", "哨": "哨", "壳": "殼", "携": "攜", "讯": "訊", "训": "訓", "记": "記", "访": "訪",
    "围": "圍", "针": "針",
    # HSK 3 Batch 5 unambiguous single-char additions
    "丽": "麗", "举": "舉", "团": "團", "邓": "鄧",
}
for _amb in ("干", "发", "后", "面", "里", "松", "台", "只", "周", "划", "复"):
    _COMMON_HANS_TO_HANT_CHARS.pop(_amb, None)


def _resolve_writing_stroke_count(wc: dict, ch: str, is_hant: bool) -> int | str:
    """Return stroke count matching the rendered glyph script (Simplified vs Traditional)."""
    if is_hant:
        sc_hant = wc.get("stroke_count_hant")
        if sc_hant:
            return sc_hant
        if ch and ch != wc.get("char") and ch in _HANT_STROKE_COUNTS:
            return _HANT_STROKE_COUNTS[ch]
    return wc.get("stroke_count") or ""


def _build_lesson_hans_to_hant_maps(lesson) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Build lesson-aware phrase & single-char Simplified->Traditional maps."""
    phrase_dict: dict[str, str] = dict(_COMMON_HANS_TO_HANT_PHRASES)
    char_candidates: dict[str, set[str]] = {}

    def _record_pair(hans: str | None, hant: str | None):
        s = (hans or "").strip()
        t = (hant or "").strip()
        if not s or not t or len(s) != len(t) or s == t:
            return
        if len(s) >= 2:
            phrase_dict[s] = t
        for sc, tc in zip(s, t):
            if sc != tc and "\u4e00" <= sc <= "\u9fff":
                char_candidates.setdefault(sc, set()).add(tc)

    _record_pair(getattr(lesson, "title_hans", None), getattr(lesson, "title_hant", None))
    for rv in getattr(lesson, "review_vocab_json", None) or []:
        if isinstance(rv, dict):
            _record_pair(rv.get("hans"), rv.get("hant"))
    for v in getattr(lesson, "vocab_json", None) or []:
        if isinstance(v, dict):
            _record_pair(v.get("hans"), v.get("hant"))
            for c in v.get("collocations") or []:
                if isinstance(c, dict):
                    _record_pair(c.get("hans"), c.get("hant"))
    for line in getattr(lesson, "lines_json", None) or []:
        if isinstance(line, dict):
            for ch_item in line.get("chars") or []:
                if isinstance(ch_item, dict):
                    _record_pair(ch_item.get("hans"), ch_item.get("hant"))
    for wc in getattr(lesson, "writing_chars_json", None) or []:
        if isinstance(wc, dict):
            _record_pair(wc.get("char"), wc.get("hant"))

    char_map = dict(_COMMON_HANS_TO_HANT_CHARS)
    for sc, tc_set in char_candidates.items():
        if len(tc_set) == 1 and sc not in ("干", "发", "后", "面", "里", "松", "台", "只", "周", "划", "复"):
            char_map[sc] = next(iter(tc_set))

    sorted_phrases = sorted(phrase_dict.items(), key=lambda kv: len(kv[0]), reverse=True)
    return sorted_phrases, char_map


def _to_hant_inline(
    text: str,
    phrase_map: list[tuple[str, str]],
    char_map: dict[str, str],
) -> str:
    """Convert inline Simplified Chinese snippets inside English copy to Traditional."""
    if not text:
        return ""
    if not any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if "\u4e00" <= ch <= "\u9fff":
            matched = False
            for src, dst in phrase_map:
                slen = len(src)
                if i + slen <= n and text[i : i + slen] == src:
                    out.append(dst)
                    i += slen
                    matched = True
                    break
            if not matched:
                out.append(char_map.get(ch, ch))
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _fonts_dir_files(prefer_tc: bool = False) -> list[str]:
    fonts_dir = (getattr(settings, "MOYUN_PDF_FONTS_DIR", "") or "").strip()
    if not fonts_dir or not os.path.isdir(fonts_dir):
        return []
    all_fonts = [
        os.path.join(fonts_dir, fname)
        for fname in sorted(os.listdir(fonts_dir))
        if fname.lower().endswith((".ttf", ".otf", ".ttc"))
    ]
    if not all_fonts:
        return []
    preferred_tag = "tc" if prefer_tc else "sc"
    primary = [p for p in all_fonts if preferred_tag in os.path.basename(p).lower()]
    rest = [p for p in all_fonts if p not in primary]
    return primary + rest


def _pick_font(
    candidates: list[str | tuple[str, int]], size: int
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for item in candidates:
        path, index = item if isinstance(item, tuple) else (item, 0)
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size, index=index)
            except Exception:
                continue
    return ImageFont.load_default()


def _zh_font(size: int, *, prefer_tc: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    zh_cands: list[str | tuple[str, int]] = list(
        _FONT_CANDIDATES_ZH_TC if prefer_tc else _FONT_CANDIDATES_ZH_SC
    )
    return _pick_font(list(_fonts_dir_files(prefer_tc=prefer_tc)) + zh_cands, size)


def _latin_font(size: int, *, prefer_tc: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    zh_cands: list[str | tuple[str, int]] = list(
        _FONT_CANDIDATES_ZH_TC if prefer_tc else _FONT_CANDIDATES_ZH_SC
    )
    return _pick_font(list(_FONT_CANDIDATES_LATIN) + list(_fonts_dir_files(prefer_tc=prefer_tc)) + zh_cands, size)


def _sanitize_pillow_text(text: str) -> str:
    """Replace glyphs prone to tofu boxes in fallback fonts with clean ASCII."""
    return (
        (text or "")
        .replace("✓", "•")
        .replace("✗", "[X]")
        .replace("×", "x")
    )


def _draw_mixed_text(
    draw: ImageDraw.ImageDraw,
    pos: tuple[float, float],
    text: str,
    fill: tuple[int, int, int],
    latin_font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    zh_font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> float:
    """Draw mixed Latin/CJK text by switching fonts on contiguous script runs."""
    clean = _sanitize_pillow_text(text)
    x, y = float(pos[0]), float(pos[1])
    if not clean:
        return x
    runs: list[tuple[bool, str]] = []
    cur_is_zh = ord(clean[0]) >= 0x2E80 or clean[0] in "→←↔"
    buf: list[str] = [clean[0]]
    for ch in clean[1:]:
        is_zh = ord(ch) >= 0x2E80 or ch in "→←↔"
        if is_zh == cur_is_zh:
            buf.append(ch)
        else:
            runs.append((cur_is_zh, "".join(buf)))
            cur_is_zh = is_zh
            buf = [ch]
    runs.append((cur_is_zh, "".join(buf)))
    for is_zh, run in runs:
        font = zh_font if is_zh else latin_font
        draw.text((x, y), run, fill=fill, font=font)
        x += draw.textlength(run, font=font)
    return x


def _font_face_css(is_hant: bool) -> str:
    sc_files = _fonts_dir_files(prefer_tc=False)
    tc_files = _fonts_dir_files(prefer_tc=True)
    css = []
    if sc_files and os.path.isfile(sc_files[0]):
        css.append(f"@font-face {{ font-family: 'MoyunCJKSC'; src: url('{Path(sc_files[0]).as_uri()}'); }}")
    if tc_files and os.path.isfile(tc_files[0]):
        css.append(f"@font-face {{ font-family: 'MoyunCJKTC'; src: url('{Path(tc_files[0]).as_uri()}'); }}")
    primary = "'MoyunCJKTC', 'Noto Serif CJK TC', 'Songti TC'" if is_hant else "'MoyunCJKSC', 'Noto Serif CJK SC', 'Songti SC'"
    css.append(f"body {{ font-family: {primary}, serif; }}")
    return "\n  ".join(css)


def _draw_tianzige_cell(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    size: int,
    *,
    char: str = "",
    guide_alpha_color: tuple[int, int, int] = (196, 190, 178),
    border_color: tuple[int, int, int] = (184, 58, 24),
    cross_color: tuple[int, int, int] = (214, 200, 192),
    font=None,
    is_model: bool = False,
) -> None:
    if is_model:
        draw.rectangle([x, y, x + size, y + size], fill=(238, 232, 218), outline=border_color, width=2)
    else:
        draw.rectangle([x, y, x + size, y + size], fill=(252, 250, 244), outline=border_color, width=1)
    mid_x = x + size // 2
    mid_y = y + size // 2
    dash = 6
    gap = 5
    pos = x + 3
    while pos < x + size - 3:
        draw.line([(pos, mid_y), (min(pos + dash, x + size - 3), mid_y)], fill=cross_color, width=1)
        pos += dash + gap
    pos = y + 3
    while pos < y + size - 3:
        draw.line([(mid_x, pos), (mid_x, min(pos + dash, y + size - 3))], fill=cross_color, width=1)
        pos += dash + gap
    if char and font is not None:
        bbox = draw.textbbox((0, 0), char, font=font)
        cw = bbox[2] - bbox[0]
        ch = bbox[3] - bbox[1]
        tx = x + (size - cw) / 2 - bbox[0]
        ty = y + (size - ch) / 2 - bbox[1]
        draw.text((tx, ty), char, fill=(40, 38, 35) if is_model else guide_alpha_color, font=font)


def _build_course_html(lesson, variant: str = "hans-a4") -> str:
    is_hant = variant.startswith("hant")
    paper = "Letter" if variant.endswith("letter") else "A4"
    char_key = "hant" if is_hant else "hans"
    is_v2 = getattr(lesson, "pedagogy_version", 1) == 2
    phrase_map, char_map = _build_lesson_hans_to_hant_maps(lesson) if is_hant else ([], {})

    def _tr_inline(val: str | None) -> str:
        s = str(val or "")
        return _to_hant_inline(s, phrase_map, char_map) if is_hant else s

    title_zh = html.escape((lesson.title_hant if is_hant else lesson.title_hans) or lesson.title_hans or "")
    title_en = html.escape(lesson.title_en or "")
    level_title = html.escape(lesson.level.title_en or "")

    sections: list[str] = []

    if is_v2:
        obj_items = "".join(f"<li>{html.escape(_tr_inline(o))}</li>" for o in (lesson.objectives_json or []))
        rev_rows = "".join(
            f"<tr><td class='zh'>{html.escape(v.get(char_key) or v.get('hans') or '')}</td>"
            f"<td class='py'>{html.escape(v.get('pinyin') or '')}</td>"
            f"<td>{html.escape(_tr_inline(v.get('meaning_en') or ''))}</td></tr>"
            for v in (lesson.review_vocab_json or [])
        )
        rev_label = html.escape(_tr_inline(lesson.review_label_en or "Warm-up & Review Phrases"))
        sections.append(
            f"<h2>01 Warm-up &amp; Review</h2>"
            f"<ul>{obj_items}</ul>"
            + (
                f"<h3>{rev_label}</h3><table><thead><tr><th>Phrase</th><th>Pinyin</th><th>Meaning</th></tr></thead><tbody>{rev_rows}</tbody></table>"
                if rev_rows
                else ""
            )
        )

    vocab_rows = []
    for v in lesson.vocab_json or []:
        w = html.escape(v.get(char_key) or v.get("hans") or "")
        py = html.escape(v.get("pinyin") or "")
        pos = html.escape(v.get("pos") or "")
        en = html.escape(_tr_inline(v.get("meaning_en") or ""))
        col_txt = ""
        if is_v2 and v.get("collocations"):
            cols = " · ".join(
                html.escape((c.get(char_key) or c.get("hans") or ""))
                for c in (v.get("collocations") or [])
                if isinstance(c, dict)
            )
            col_txt = f"<div class='tr'>{cols}</div>"
        vocab_rows.append(f"<tr><td class='zh'>{w}</td><td class='py'>{py}</td><td>{pos}</td><td>{en}{col_txt}</td></tr>")
    sec_v_num = "02" if is_v2 else "01"
    sec_v_title = "Core Vocabulary &amp; Collocations" if is_v2 else "Vocabulary"
    sections.append(
        f"<h2>{sec_v_num} {sec_v_title}</h2>"
        f"<table><thead><tr><th>Word</th><th>Pinyin</th><th>POS</th><th>Meaning</th></tr></thead><tbody>{''.join(vocab_rows)}</tbody></table>"
    )

    line_blocks = []
    last_scene = None
    for line in lesson.lines_json or []:
        if is_v2 and line.get("scene_index") is not None and line.get("scene_index") != last_scene:
            last_scene = line.get("scene_index")
            stitle = html.escape(_tr_inline(line.get("scene_title_en") or f"Scene {last_scene + 1}"))
            line_blocks.append(f"<h3>{stitle}</h3>")
        spk = html.escape(line.get("speaker_label_en") or line.get("speaker") or "")
        ruby = "".join(
            f"<ruby>{html.escape(c.get(char_key) or c.get('hans') or '')}<rt>{html.escape(c.get('pinyin') or '')}</rt></ruby>{html.escape(c.get('punct_after') or '')}"
            for c in (line.get("chars") or [])
        )
        tr = html.escape(line.get("translation_en") or "")
        spk_html = f"<span class='spk'>{spk}:</span> " if spk else ""
        line_blocks.append(f"<div class='line'><p>{spk_html}{ruby}</p><p class='tr'>{tr}</p></div>")
    sec_d_num = "03" if is_v2 else "02"
    sec_d_title = "Progressive Dialogues (Scene 1–3)" if is_v2 else "Dialogue / Listening Lines"
    sections.append(f"<h2>{sec_d_num} {sec_d_title}</h2>{''.join(line_blocks)}")

    grammar_blocks = []
    for g in lesson.grammar_json or []:
        title_disp = _tr_inline(g.get("title_en") or "").strip()
        pat_disp = _tr_inline(g.get("pattern") or "").strip()
        gtitle = html.escape(title_disp)
        gpat_html = (
            f"<p class='pat'>{html.escape(pat_disp)}</p>"
            if pat_disp and pat_disp not in title_disp
            else ""
        )
        gexp = html.escape(_tr_inline(g.get("explanation_en") or ""))
        mistake = (
            f"<p class='mistake'><strong>Common mistake:</strong> {html.escape(_tr_inline(g['common_mistake_en']))}</p>"
            if is_v2 and g.get("common_mistake_en")
            else ""
        )
        grammar_blocks.append(f"<div class='gcard'><h3>{gtitle}</h3>{gpat_html}<p>{gexp}</p>{mistake}</div>")
    sec_g_num = "04" if is_v2 else "03"
    sec_g_title = "Grammar Patterns &amp; Common Mistakes" if is_v2 else "Key Rules &amp; Patterns"
    sections.append(f"<h2>{sec_g_num} {sec_g_title}</h2>{''.join(grammar_blocks)}")

    if is_v2 and (lesson.writing_chars_json or []):
        rows_html = []
        for wc in lesson.writing_chars_json or []:
            if not isinstance(wc, dict):
                continue
            ch_raw = (wc.get("hant") if is_hant and wc.get("hant") else wc.get("char")) or ""
            ch = html.escape(ch_raw)
            py = html.escape(wc.get("pinyin") or "")
            sc_val = _resolve_writing_stroke_count(wc, ch_raw, is_hant)
            strokes = html.escape(str(sc_val or ""))
            sc_unit = "stroke" if sc_val == 1 else "strokes"
            cells = f"<td class='tz model'>{ch}</td>" + "".join(
                f"<td class='tz trace'>{ch if i < 2 else ''}</td>" for i in range(8)
            )
            rows_html.append(
                f"<div class='tz-row'><div class='tz-meta'>{ch} · {py} · {strokes} {sc_unit}</div>"
                f"<table class='tz-grid'><tr>{cells}</tr></table></div>"
            )
        sections.append(f"<h2>05 Guided Writing Grid (14mm × 14mm · 9 cells/row)</h2>{''.join(rows_html)}")

    return f"""<!DOCTYPE html>
<html lang="{'zh-Hant' if is_hant else 'zh-Hans'}">
<head>
<meta charset="utf-8" />
<style>
  @page {{ size: {paper}; margin: 16mm 14mm; @bottom-center {{ content: "MOYUN · {paper} · Page " counter(page) " of " counter(pages); font-size: 8pt; color: #5e5a52; }} }}
  {_font_face_css(is_hant)}
  body {{ color: #141414; background: #f4f0e6; line-height: 1.55; font-size: 9.5pt; }}
  .badge {{ color: #a32f13; font-size: 8.5pt; font-weight: bold; text-transform: uppercase; letter-spacing: 0.08em; }}
  h1 {{ font-size: 19pt; margin: 4pt 0 2pt; }}
  h2 {{ font-size: 11.5pt; border-bottom: 1.5pt solid #141414; padding-bottom: 3pt; margin-top: 13pt; }}
  h3 {{ font-size: 10pt; color: #1f4e8c; margin: 8pt 0 4pt; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 5pt; }}
  th, td {{ border: 0.75pt solid #c9c1b0; padding: 4pt 6pt; text-align: left; vertical-align: top; }}
  .zh {{ font-size: 12.5pt; font-weight: bold; }}
  .py {{ color: #a32f13; }}
  .line {{ margin: 6pt 0; break-inside: avoid; }}
  .spk {{ font-weight: bold; color: #1f4e8c; }}
  .tr {{ margin: 2pt 0 0; color: #5e5a52; font-size: 9pt; }}
  ruby rt {{ font-size: 7pt; color: #a32f13; }}
  .gcard {{ border: 1pt solid #141414; padding: 7pt; margin: 5pt 0; background: #fbf8f0; break-inside: avoid; }}
  .pat {{ color: #1f4e8c; font-weight: bold; margin: 2pt 0; }}
  .mistake {{ color: #a32f13; font-size: 8.8pt; margin: 4pt 0 0; }}
  .tz-row {{ margin: 6pt 0; break-inside: avoid; }}
  .tz-meta {{ font-size: 8.5pt; color: #5e5a52; margin-bottom: 2pt; }}
  .tz-grid {{ width: auto; border-collapse: collapse; }}
  .tz {{ width: 14mm; height: 14mm; text-align: center; vertical-align: middle; border: 0.75pt solid #a32f13; font-size: 24pt; padding: 0; }}
  .tz.model {{ background: #eee8da; color: #141414; }}
  .tz.trace {{ background: #fcfaf4; color: #c4beb2; }}
  .disc {{ margin-top: 14pt; border-top: 0.75pt solid #8e8778; padding-top: 6pt; font-size: 7.5pt; color: #5e5a52; }}
</style>
</head>
<body>
  <div class="badge">MOYUN · {level_title} · Unit {lesson.unit_number} Lesson {lesson.lesson_order}</div>
  <h1>{title_zh} — {title_en}</h1>
  <p>{html.escape(_tr_inline(lesson.summary_en or ''))}</p>
  {''.join(sections)}
  <p class="disc">{html.escape(_DISCLAIMER)}</p>
</body>
</html>"""


def _render_course_pillow_multipage(lesson, output_abs_path: str, variant: str = "hans-a4") -> None:
    is_hant = variant.startswith("hant")
    paper_key = "letter" if variant.endswith("letter") else "a4"
    char_key = "hant" if is_hant else "hans"
    is_v2 = getattr(lesson, "pedagogy_version", 1) == 2
    phrase_map, char_map = _build_lesson_hans_to_hant_maps(lesson) if is_hant else ([], {})

    def _tr_inline(val: str | None) -> str:
        s = str(val or "")
        return _to_hant_inline(s, phrase_map, char_map) if is_hant else s

    width, height = _PAGE_SIZES[paper_key]
    bg, ink, muted, red, blue, rule = (244, 240, 230), (20, 20, 20), (94, 90, 82), (163, 47, 19), (31, 78, 140), (201, 193, 176)

    f_kicker = _latin_font(18, prefer_tc=is_hant)
    f_kicker_zh = _zh_font(18, prefer_tc=is_hant)
    f_title_zh = _zh_font(48, prefer_tc=is_hant)
    f_title_en = _latin_font(26, prefer_tc=is_hant)
    f_title_en_zh = _zh_font(26, prefer_tc=is_hant)
    f_sec = _latin_font(21, prefer_tc=is_hant)
    f_zh = _zh_font(26, prefer_tc=is_hant)
    f_zh_latin = _latin_font(26, prefer_tc=is_hant)
    f_tz = _zh_font(52, prefer_tc=is_hant)
    f_body = _latin_font(19, prefer_tc=is_hant)
    f_body_zh = _zh_font(19, prefer_tc=is_hant)
    f_small = _latin_font(15, prefer_tc=is_hant)
    f_small_zh = _zh_font(15, prefer_tc=is_hant)

    pages: list[Image.Image] = []

    def new_page():
        im = Image.new("RGB", (width, height), bg)
        d = ImageDraw.Draw(im)
        d.rectangle([42, 42, width - 42, height - 42], outline=ink, width=3)
        d.rectangle([52, 52, width - 52, height - 52], outline=rule, width=1)
        pages.append(im)
        return d, 92

    draw, y = new_page()
    x_l = 90
    max_y = height - 140

    def ensure_space(needed: int):
        nonlocal draw, y
        if y + needed > max_y:
            draw, y = new_page()

    paper_label = "US LETTER" if paper_key == "letter" else "A4"
    script_label = "TRADITIONAL 繁體" if is_hant else "SIMPLIFIED 简体"
    _draw_mixed_text(draw, (x_l, y), f"MOYUN · {lesson.level.title_en}", red, f_kicker, f_kicker_zh)
    _draw_mixed_text(draw, (width - 420, y), f"{paper_label} · {script_label}", muted, f_kicker, f_kicker_zh)
    y += 34
    draw.line([x_l, y, width - x_l, y], fill=ink, width=2)
    y += 28
    title_zh = (lesson.title_hant if is_hant else lesson.title_hans) or lesson.title_hans or ""
    _draw_mixed_text(draw, (x_l, y), title_zh, ink, _latin_font(48, prefer_tc=is_hant), f_title_zh)
    y += 62
    _draw_mixed_text(draw, (x_l, y), lesson.title_en or "", muted, f_title_en, f_title_en_zh)
    y += 42
    for wrapped in textwrap.wrap(_sanitize_pillow_text(_tr_inline(lesson.summary_en or "")), width=78):
        _draw_mixed_text(draw, (x_l, y), wrapped, ink, f_body, f_body_zh)
        y += 26
    y += 16

    if is_v2:
        ensure_space(80)
        draw.text((x_l, y), "01  WARM-UP & REVIEW", fill=red, font=f_sec)
        y += 30
        draw.line([x_l, y, width - x_l, y], fill=ink, width=2)
        y += 14
        for obj in lesson.objectives_json or []:
            for wline in textwrap.wrap(f"• {_sanitize_pillow_text(_tr_inline(str(obj)))}", width=82):
                ensure_space(26)
                _draw_mixed_text(draw, (x_l, y), wline, ink, f_small, f_small_zh)
                y += 22
        if lesson.review_vocab_json:
            y += 10
            ensure_space(36)
            _draw_mixed_text(draw, (x_l, y), _tr_inline(lesson.review_label_en or "Warm-up Phrases"), blue, f_body, f_body_zh)
            y += 28
            for rv in lesson.review_vocab_json or []:
                ensure_space(36)
                rw = (rv.get(char_key) or rv.get("hans") or "").strip()
                rpy = (rv.get("pinyin") or "").strip()
                ren = _tr_inline((rv.get("meaning_en") or "").strip())
                _draw_mixed_text(draw, (x_l + 12, y), f"{rw}  {rpy}  —  {ren}", ink, f_body, f_body_zh)
                y += 30
        y += 16

    # Core Vocabulary
    ensure_space(60)
    sec_v = "02  CORE VOCABULARY & COLLOCATIONS" if is_v2 else "01  VOCABULARY"
    draw.text((x_l, y), sec_v, fill=red, font=f_sec)
    y += 32
    draw.line([x_l, y, width - x_l, y], fill=ink, width=2)
    y += 16
    for v in lesson.vocab_json or []:
        has_col = bool(is_v2 and v.get("collocations"))
        ensure_space(64 if has_col else 46)
        w = (v.get(char_key) or v.get("hans") or "").strip()
        py = (v.get("pinyin") or "").strip()
        pos = (v.get("pos") or "").strip()
        en = _tr_inline((v.get("meaning_en") or "").strip())
        _draw_mixed_text(draw, (x_l, y), w, ink, f_zh_latin, f_zh)
        draw.text((x_l + 150, y + 6), py, fill=red, font=f_body)
        draw.text((x_l + 370, y + 6), f"[{pos}]", fill=blue, font=f_small)
        _draw_mixed_text(draw, (x_l + 460, y + 6), en[:54], ink, f_body, f_body_zh)
        y += 38
        if has_col:
            cols = " · ".join(
                (c.get(char_key) or c.get("hans") or "").strip()
                for c in (v.get("collocations") or [])
                if isinstance(c, dict)
            )
            _draw_mixed_text(draw, (x_l + 150, y), f"Collocations: {cols}", muted, f_small, f_small_zh)
            y += 22
        draw.line([x_l, y - 4, width - x_l, y - 4], fill=rule, width=1)
        y += 6

    y += 16
    ensure_space(60)
    sec_d = "03  PROGRESSIVE DIALOGUES" if is_v2 else "02  DIALOGUE / LISTENING LINES"
    draw.text((x_l, y), sec_d, fill=red, font=f_sec)
    y += 32
    draw.line([x_l, y, width - x_l, y], fill=ink, width=2)
    y += 16
    last_scene = None
    for line in lesson.lines_json or []:
        if is_v2 and line.get("scene_index") is not None and line.get("scene_index") != last_scene:
            last_scene = line.get("scene_index")
            ensure_space(130)
            stitle = _tr_inline(line.get("scene_title_en") or f"Scene {last_scene + 1}")
            _draw_mixed_text(draw, (x_l, y), stitle, blue, f_body, f_body_zh)
            y += 28
        spk = (line.get("speaker_label_en") or line.get("speaker") or "").strip()
        zh_text = "".join(
            f"{(c.get(char_key) or c.get('hans') or '').strip()}{(c.get('punct_after') or '').strip()}"
            for c in (line.get("chars") or [])
        )
        py_text = " ".join((c.get("pinyin") or "").strip() for c in (line.get("chars") or []) if c.get("pinyin"))
        tr = (line.get("translation_en") or "").strip()
        py_lines = textwrap.wrap(py_text, width=88) or [""]
        tr_lines = textwrap.wrap(_sanitize_pillow_text(tr), width=80)
        ensure_space(46 + 22 * len(py_lines) + 24 * len(tr_lines))
        prefix = f"{spk}: " if spk else ""
        _draw_mixed_text(draw, (x_l, y), f"{prefix}{zh_text}", ink, f_zh_latin, f_zh)
        y += 34
        for py_line in py_lines:
            draw.text((x_l + 20, y), py_line, fill=red, font=f_small)
            y += 22
        for wrapped in tr_lines:
            _draw_mixed_text(draw, (x_l + 20, y), wrapped, muted, f_body, f_body_zh)
            y += 24
        y += 12

    y += 14
    ensure_space(60)
    sec_g = "04  GRAMMAR PATTERNS & COMMON MISTAKES" if is_v2 else "03  RULES & PATTERNS"
    draw.text((x_l, y), sec_g, fill=red, font=f_sec)
    y += 32
    draw.line([x_l, y, width - x_l, y], fill=ink, width=2)
    y += 16
    for g in lesson.grammar_json or []:
        wrapped_exp = textwrap.wrap(_sanitize_pillow_text(_tr_inline(g.get("explanation_en") or "")), width=78)
        wrapped_mis = (
            textwrap.wrap(f"[X] Common mistake: {_sanitize_pillow_text(_tr_inline(g['common_mistake_en']))}", width=78)
            if is_v2 and g.get("common_mistake_en")
            else []
        )
        ensure_space(60 + 22 * (len(wrapped_exp) + len(wrapped_mis)))
        title_disp = _tr_inline(g.get("title_en") or "").strip()
        pat_disp = _tr_inline(g.get("pattern") or "").strip()
        _draw_mixed_text(draw, (x_l, y), title_disp, ink, f_body, f_body_zh)
        y += 26
        if pat_disp and pat_disp not in title_disp:
            _draw_mixed_text(draw, (x_l + 16, y), pat_disp[:80], blue, f_body, f_body_zh)
            y += 26
        for wline in wrapped_exp:
            _draw_mixed_text(draw, (x_l + 16, y), wline, muted, f_small, f_small_zh)
            y += 21
        for mline in wrapped_mis:
            _draw_mixed_text(draw, (x_l + 16, y), mline, red, f_small, f_small_zh)
            y += 21
        y += 14

    if is_v2 and (lesson.writing_chars_json or []):
        # Exact 14mm x 14mm at 150 DPI => 14 * 150 / 25.4 ≈ 83 px, 9 cells/row
        cell_px = 83
        cells_per_row = 9
        grid_gap = 0
        row_needed = 30 + cell_px + 26
        # Keep the printable writing practice sheet neatly together on its own page.
        if y > 150:
            draw, y = new_page()
        draw.text((x_l, y), "05  GUIDED WRITING GRID (14mm x 14mm, 9 CELLS/ROW)", fill=red, font=f_sec)
        y += 32
        draw.line([x_l, y, width - x_l, y], fill=ink, width=2)
        y += 18
        for wc in lesson.writing_chars_json or []:
            if not isinstance(wc, dict):
                continue
            ensure_space(row_needed)
            ch = (wc.get("hant") if is_hant and wc.get("hant") else wc.get("char")) or ""
            py = str(wc.get("pinyin") or "")
            sc = _resolve_writing_stroke_count(wc, ch, is_hant)
            sc_unit = "stroke" if sc == 1 else "strokes"
            _draw_mixed_text(draw, (x_l, y), f"{ch}  ({py})  ·  {sc or ''} {sc_unit}", muted, f_small, f_small_zh)
            y += 24
            for col in range(cells_per_row):
                cx = x_l + col * (cell_px + grid_gap)
                _draw_tianzige_cell(
                    draw,
                    cx,
                    y,
                    cell_px,
                    char=ch if col < 3 else "",
                    border_color=red,
                    font=f_tz,
                    is_model=(col == 0),
                )
            y += cell_px + 24

    total = len(pages)
    for pidx, im in enumerate(pages, start=1):
        d = ImageDraw.Draw(im)
        fy = height - 118
        d.line([x_l, fy - 10, width - x_l, fy - 10], fill=rule, width=1)
        disc_lines = textwrap.wrap(_DISCLAIMER, width=98)
        for i, wline in enumerate(disc_lines):
            d.text((x_l, fy + i * 18), wline, fill=muted, font=f_small)
        d.text((width - 210, fy + max(len(disc_lines) - 1, 1) * 18), f"Page {pidx} / {total}", fill=muted, font=f_small)

    tmp_path = f"{output_abs_path}.tmp"
    try:
        pages[0].save(
            tmp_path,
            format="PDF",
            resolution=150.0,
            save_all=True,
            append_images=pages[1:],
        )
        os.replace(tmp_path, output_abs_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def render_course_lesson_pdf(lesson, output_abs_path: str, variant: str = "hans-a4") -> str:
    """Render 4-variant multi-page lesson PDF. Production forbids silent Pillow fallback."""
    os.makedirs(os.path.dirname(output_abs_path), exist_ok=True)
    tmp_path = f"{output_abs_path}.tmp"
    allow_fallback = bool(
        getattr(settings, "DEBUG", False)
        or getattr(settings, "MOYUN_ALLOW_PILLOW_PDF_FALLBACK", False)
    )
    try:
        from weasyprint import HTML

        html_str = _build_course_html(lesson, variant=variant)
        HTML(string=html_str).write_pdf(tmp_path)
        os.replace(tmp_path, output_abs_path)
        return "weasyprint"
    except Exception as exc:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        if not allow_fallback:
            logger.error("WeasyPrint course PDF rendering failed (fallback disabled in prod): %s", exc)
            raise
        logger.warning("WeasyPrint unavailable (%s); using multi-page Pillow fallback.", exc)
        _render_course_pillow_multipage(lesson, output_abs_path, variant=variant)
        return "pillow_fallback"
