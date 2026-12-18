# -*- coding: utf-8 -*-
"""真实生活田野启发用的纯数据（非实时信息）。

由 life-online 子代理整理，研究截点见 RESEARCH_META。
NEW_DISHES_STAGE 与 REAL_AFTERSCHOOL 是可改写的合成设计建议，
不是真实学生逐字自述；REAL_COLLEGE_FOOD 只记录菜名/品类及来源，
不含虚假点评、评分或经营承诺。初高中生活条目均非性化。
SOURCE_INDEX 的凭据来自实际读取的公开原文；引用请保留来源编号。
"""
RESEARCH_META = {
  "research_date": "2026-12-18",
  "intended_use": "maibot-student-life 的离线生活模拟灵感库；菜品名称、日常场景与文案种子，不是实时校园信息。",
  "evidence_policy": "SOURCE_INDEX 只列本轮实际读取的来源。evidence_level 说明证据强度；source_ids 是背景或名称出处，不等同于该合成情景或偏好为实测。无 source_ids 的项目明确是设计示例或用户指定主题。",
  "synthetic_policy": "REAL_AFTERSCHOOL 全部为重组合成的 illustrative scenarios，不是学生逐字自述、真实账号或观察日志；NEW_DISHES_STAGE 是设计搭配建议。不要用这些记录向用户声称“你的同学都这样”。",
  "privacy_minor_policy": "初高中只涉及非性化日常、同伴、学习、消费、手机与轻度暗恋小心思；不包含未成年人性内容、真实身份定位或规避监护的操作指导。",
  "sampling_limit": "田野样本异质且多为单校/单观察者/小样本/旧报道/官方宣传；不可外推全国比例、当前价格或普遍经历。学校自造设定优先于本文案例校。",
  "time_place_rule": "时段、地点类型、口感想象请作为可调参数；S09 等菜单仅证明该页出现过该名称或品类。不要把江苏大学、厦门工学院、山东大学、福建师大、清华等默认成玩家所在学校。"
}

SOURCE_INDEX = {
  "S01": {
    "title": "县城高中代课观察（转写）",
    "outlet": "虎嗅／行业研习",
    "date": "2023-04-06",
    "url": "https://www.huxiu.com/article/1069934.html",
    "tier": "participant_observation"
  },
  "S02": {
    "title": "在县中，有些学生连上厕所都要憋着",
    "outlet": "澎湃新闻·镜相",
    "date": "2025-04-08",
    "url": "https://m.thepaper.cn/newsDetail_forward_30258821",
    "tier": "reported_field_case"
  },
  "S03": {
    "title": "每节15元明码标价，高校“代课”为何暗流涌动",
    "outlet": "湖南日报·新湖南",
    "date": "2025-11",
    "url": "https://m.voc.com.cn/xhn/news/202511/31000784.html",
    "tier": "news_interviews_not_universal"
  },
  "S05": {
    "title": "新生开学特辑",
    "outlet": "厦门工学院商学院",
    "date": "2023-10-31",
    "url": "https://www.xit.edu.cn/sxx/2023/1031/c1562a56557/page.htm",
    "tier": "official_campus_feature"
  },
  "S06": {
    "title": "山东大学，太宝藏了吧！",
    "outlet": "山东大学媒体号",
    "date": "2025-07-16",
    "url": "https://www.media.sdu.edu.cn/info/1002/38354.htm",
    "tier": "official_campus_feature"
  },
  "S07": {
    "title": "校园占座风云四起 你争我抢该与不该",
    "outlet": "中国海洋大学新闻网",
    "date": "2013-10-23",
    "url": "https://news.ouc.edu.cn/2013/1023/c90a64275/page.htm",
    "tier": "historical_student_news"
  },
  "S08": {
    "title": "华东师大高教所论坛报道（转上海观察）",
    "outlet": "华东师范大学官网",
    "date": "2018-09-22",
    "url": "https://www.ecnu.edu.cn/info/1095/4253.htm",
    "tier": "institutional_news_research_summary"
  },
  "S09": {
    "title": "餐饮服务",
    "outlet": "江苏大学后勤管理处",
    "date": "页面未标日期；2026-12-18读取",
    "url": "https://hqc.ujs.edu.cn/HOMEPAGE/fwzn/cyfw.htm",
    "tier": "official_dining_directory"
  },
  "S10": {
    "title": "考研季 占座大战愈演愈烈——本市七所高校占座现象抽样调查",
    "outlet": "南开大学新闻网转天津日报",
    "date": "2014-11-17",
    "url": "https://news.nankai.edu.cn/mtnk/system/2014/11/17/000209152.shtml",
    "tier": "historical_small_sample"
  },
  "S11": {
    "title": "遇到问题先去社交媒体搜答案——初中生网络依赖现象调查",
    "outlet": "法治日报／新华网",
    "date": "2025-10-14",
    "url": "https://www.news.cn/politics/20251014/f3794cb8e391455a8445d165ae123b91/c.html",
    "tier": "news_interviews_qualitative"
  },
  "S12": {
    "title": "那可是青春的回忆啊！跟学校小卖部说再见，你愿意吗？",
    "outlet": "台州晚报／浙江在线",
    "date": "2019-03-18",
    "url": "https://cs.zjol.com.cn/msbt/201903/t20190318_9687905.shtml",
    "tier": "historical_local_report"
  },
  "S15": {
    "title": "好朋友与“陌生人”：大学生怎么看社交",
    "outlet": "中国青年报／新华网",
    "date": "2025-02-21",
    "url": "https://www.news.cn/edu/20250221/178cd3307676401381836d87ac4d3562/c.html",
    "tier": "three_student_roundtable"
  },
  "S16": {
    "title": "帝王蟹“进出”高校食堂之争背后：大学生们的口味早变了",
    "outlet": "澎湃新闻·美数课",
    "date": "2025-11-06",
    "url": "https://m.thepaper.cn/newsDetail_forward_31847365",
    "tier": "news_data_secondary_industry_reports"
  },
  "S17": {
    "title": "最美味的论文致谢出现了",
    "outlet": "中国青年报校园／潮新闻",
    "date": "2026-07-10",
    "url": "http://m.cyol.com/gb/xiaoyuan/articles/2026-07/10/content_BbP4eKil2K.html",
    "tier": "graduation_memory_feature"
  },
  "S18": {
    "title": "熙熙攘攘的烟火气里，是否有你的归属？",
    "outlet": "中国青年报客户端",
    "date": "2022-02-16",
    "url": "http://m.cyol.com/gb/articles/2022-02/16/content_4BJjAiWnz.html",
    "tier": "campus_walkthrough_feature"
  },
  "S19": {
    "title": "安全、健康、好吃的轻食追求能否在更多高校食堂实现",
    "outlet": "中国青年报",
    "date": "2026-05-02",
    "url": "https://zqb.cyol.com/pc/content/202605/02/content_425374.html",
    "tier": "reported_student_experiences"
  },
  "S20": {
    "title": "选课如用兵：严出时代的抢课风暴",
    "outlet": "中国青年报",
    "date": "2019-02-25",
    "url": "http://zqb.cyol.com/html/2019-02/25/nw.D110000zgqnb_20190225_3-05.htm",
    "tier": "historical_campus_report"
  },
  "S21": {
    "title": "2024年秋季学期“百团大战”学生社团联合招新活动举行",
    "outlet": "清华大学新闻网",
    "date": "2024-10-17",
    "url": "https://www.tsinghua.edu.cn/info/1660/114546.htm",
    "tier": "official_event_report"
  },
  "S22": {
    "title": "疫情防控倒逼高校打通快递“最后一公里”",
    "outlet": "中国青年报",
    "date": "2020-11-30",
    "url": "http://zqb.cyol.com/html/2020-11/30/nw.D110000zgqnb_20201130_2-05.htm",
    "tier": "pandemic_period_report"
  },
  "S23": {
    "title": "大学生到底该有多少生活费？",
    "outlet": "新浪财经转载编辑稿（综合调查）",
    "date": "2025-06-03",
    "url": "https://finance.sina.com.cn/wm/2025-06-03/doc-ineyuyex3251433.shtml",
    "tier": "media_synthesis_of_secondary_surveys"
  },
  "S24": {
    "title": "东区四食堂一楼菜单",
    "outlet": "苏州大学后勤官网",
    "date": "2020-01-06",
    "url": "https://sdss.suda.edu.cn/9b/93/c15294a367507/page.htm",
    "tier": "historical_official_weekly_menu"
  }
}

NEW_DISHES_STAGE = [
  {
    "id": "N01",
    "stage": "junior",
    "moment": "放学后或课间",
    "idea": "小卖部买一包能和同学分着吃的小零食，顺手看看新到的笔和本子。",
    "fit": "同学关系、有限零花钱、校门小店的实际去处。",
    "source_ids": [
      "S12"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "S12 为2019年小卖部记忆；现代学校可能有自动售货机或校门文具店。"
  },
  {
    "id": "N02",
    "stage": "junior",
    "moment": "到家后、写作业前",
    "idea": "书包一放先摸手机刷一小会儿短视频，刷到偶像或好笑的片段，再被叫去吃饭/写作业。",
    "fit": "放学后的缓冲、自主支配的几分钟、亲子协商。",
    "source_ids": [
      "S11"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "不把手机使用写成成瘾；S11还包含查资料、兴趣和同伴联络。"
  },
  {
    "id": "N03",
    "stage": "junior",
    "moment": "周末下午",
    "idea": "和合得来的同学约校门附近小店，一人一杯平价饮品或一份炸物小吃，坐着聊班级八卦。",
    "fit": "不只补能量，也是同伴相聚和短暂离开学校/家庭监督的场景。",
    "source_ids": [
      "S12",
      "S11"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "中学奶茶消费是合成写法；本轮未把特定县级奶茶店价格作为普遍证据。"
  },
  {
    "id": "N04",
    "stage": "senior",
    "moment": "早读前",
    "idea": "路上吃包子/鸡蛋，或带面包豆浆进教室；没来得及吃就等早读后课间补两口。",
    "fit": "6:30—7:20 左右到校/早读的紧张窗口，早餐是可牺牲项。",
    "source_ids": [
      "S01",
      "S02"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "具体吃食为合成示例；S01/S02仅支撑时刻与节奏。"
  },
  {
    "id": "N05",
    "stage": "senior",
    "moment": "上午/下午课间",
    "idea": "和同桌快速去小超市/售货机买水或面包，偶尔分一包辣味零食，铃响前跑回教室。",
    "fit": "10分钟课间、压力零食和微小违纪的混合。",
    "source_ids": [
      "S01"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "S01确认校内有小超市；具体商品是模拟建议，不写成普遍违纪。"
  },
  {
    "id": "N06",
    "stage": "senior",
    "moment": "晚自习后",
    "idea": "和同伴顺路在校门外小吃摊买一份热乎的煎饼、烤肠或炒饭，边走边决定谁先到家。",
    "fit": "晚自习结束后的补偿、结伴与校门周边夜生活。",
    "source_ids": [
      "S01"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "S01描写校门外小吃街；单份菜名为合成，非某校真实成交。"
  },
  {
    "id": "N07",
    "stage": "senior",
    "moment": "走读生午/晚餐或周末",
    "idea": "回家吃一碗热汤面/家常炒菜，家长顺手问两句学校，饭后还要收书包回去自习。",
    "fit": "走读与陪读的热饭/家庭监督差异，不必设成溺爱或冲突。",
    "source_ids": [
      "S01",
      "S02"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "S01确认有走读、附近租房；S02的舒怡为走读。饭菜与对话为合成。"
  },
  {
    "id": "N08",
    "stage": "college",
    "moment": "早八前的食堂早餐",
    "idea": "窗口随手挑包子、油条、白煮蛋、玉米、红薯或南瓜；起晚了就只拿方便带走的。",
    "fit": "早八分数高低直接改变早餐选择。",
    "source_ids": [
      "S19"
    ],
    "evidence_level": "source_based_menu_options_design_suggestion",
    "note": "S19提到一位健身学生的食堂早餐选项；不是每校窗口齐全或每人这样吃。"
  },
  {
    "id": "N09",
    "stage": "college",
    "moment": "减脂期早餐",
    "idea": "白煮蛋加玉米或红薯，热量与省钱都算得清；看见油条包子会馋但今天先这样。",
    "fit": "健康/口味/钱的三角，不是只靠意志力。",
    "source_ids": [
      "S19"
    ],
    "evidence_level": "source_based_menu_options_design_suggestion",
    "note": "基于S19早餐举例的模拟搭配，不是营养处方。"
  },
  {
    "id": "N10",
    "stage": "college",
    "moment": "下午自习或没课空档",
    "idea": "和同学拼单或自己买杯现制奶茶/咖啡，放桌边慢慢喝，权当今天的一点小奖励。",
    "fit": "现制饮品进校园与社交/情绪补给；可分“真的想喝”与“跟单”。",
    "source_ids": [
      "S16",
      "S23"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "品牌校园店是行业样本，不给每所校默认上架；不写每天必喝。"
  },
  {
    "id": "N11",
    "stage": "college",
    "moment": "正餐食堂风味档口",
    "idea": "麻辣香锅/麻辣烫挑菜：想吃辣和肉，又提醒自己多拿绿叶菜、菌菇和蛋，少拿淀粉丸子。",
    "fit": "重口需求与轻食化调整可在同一顿里发生。",
    "source_ids": [
      "S19",
      "S05",
      "S09"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "档口品类真实多见；具体“减脂自选”是S19学生的调整法，不是档口招牌套餐。"
  },
  {
    "id": "N12",
    "stage": "college",
    "moment": "宿舍夜宵/晚课后",
    "idea": "嫌食堂今晚太油或太晚没窗口，回宿舍用开水烫青菜，配轻食外卖或一包肉食，省钱又想补蛋白。",
    "fit": "宿舍极简厨房、外卖与食堂时间窗的替代。",
    "source_ids": [
      "S19",
      "S09"
    ],
    "evidence_level": "illustrative_design_suggestion",
    "note": "S19记录校外轻食、开水烫青菜、便利店和网购肉食；不是每间宿舍都可用电器。"
  }
]

REAL_AFTERSCHOOL = [
  {
    "id": "A01",
    "stage": "junior",
    "time_window": "放学后",
    "place_type": "校门小店/小卖部",
    "activity": "和同学分零食、买文具，顺便把今天没聊完的话说完",
    "script_seed": "铃声一响，几个孩子挤到小卖部门口；有人只想买支笔，结果陪朋友挑了十分钟零食，回家的路比平时慢。",
    "social_mode": "small_group",
    "phone_role": "基本无屏幕；现金/饭卡或家长支付视设定",
    "source_ids": [
      "S12"
    ],
    "evidence_level": "composite_illustrative",
    "note": "小店记忆取S12，人物与情节合成；学校管理变化要允许替代地点。"
  },
  {
    "id": "A02",
    "stage": "junior",
    "time_window": "回家后",
    "place_type": "家里书桌/客厅",
    "activity": "写作业前刷短视频、看偶像动态，短暂从学校切回自己的世界",
    "script_seed": "书包还靠在椅边，手机里一条新动态让眼睛亮了一下；家长喊吃饭时很快把页面切回学习界面。",
    "social_mode": "solitary_private",
    "phone_role": "娱乐、追星、自主调节；可能在意家长查看",
    "source_ids": [
      "S11"
    ],
    "evidence_level": "composite_illustrative",
    "note": "S11为受访者丁薇的媒介使用；不能推广成所有初中生都切后台躲检查。"
  },
  {
    "id": "A03",
    "stage": "junior",
    "time_window": "晚饭后",
    "place_type": "家里/班级群聊",
    "activity": "群里问作业、对答案，顺便被拉进八卦或兴趣话题",
    "script_seed": "先发一句“最后一题谁会”，得到答案后没退出群，又看同学为一件小事刷了一串表情包。",
    "social_mode": "group_chat",
    "phone_role": "学习求助与同伴归属同一入口",
    "source_ids": [
      "S11"
    ],
    "evidence_level": "composite_illustrative",
    "note": "S11支持社交群聊是关系与信息场；具体对话题目为合成。"
  },
  {
    "id": "A04",
    "stage": "junior",
    "time_window": "课堂/自习间隙",
    "place_type": "教室座位",
    "activity": "传纸条，约放学买东西或只写一句只有两个人懂的暗号",
    "script_seed": "折叠的小纸条沿着几排课桌挪过去；打开只有半句八卦和一个笑脸，写的人假装认真看黑板。",
    "social_mode": "dyad_secret",
    "phone_role": "纸笔替代屏幕的私密交流",
    "source_ids": [
      "S01"
    ],
    "evidence_level": "composite_illustrative",
    "note": "课堂小动作属模拟想象；S01是高中观察不专属初中。保持轻松、不违法不危险。"
  },
  {
    "id": "A05",
    "stage": "junior",
    "time_window": "周末",
    "place_type": "家附近小店/街区",
    "activity": "和朋友吃平价小吃、喝杯饮料，可能把没写完的作业带出去装装样子",
    "script_seed": "桌上摊着练习册，笔半天没动，饮料先见底；聊到喜欢的球赛和班里趣事，约定下次谁先到。",
    "social_mode": "small_group",
    "phone_role": "拍照/回消息可选，不是主角",
    "source_ids": [
      "S11",
      "S12"
    ],
    "evidence_level": "composite_illustrative",
    "note": "合成日常；消费水平依家庭与城市调，勿将奶茶当所有初中生的标准。"
  },
  {
    "id": "A06",
    "stage": "senior",
    "time_window": "早读前",
    "place_type": "到校路上/教室",
    "activity": "赶昨晚没完成的作业，问同桌答案，或在早读前把早餐解决",
    "script_seed": "进教室第一句不是问好，是压低声音问“第几页”；面包塞在桌肚里，老师进来时所有人忽然整齐翻开同一本。",
    "social_mode": "classmate_coordination",
    "phone_role": "前一晚群聊问作业，早晨多半顾不上",
    "source_ids": [
      "S01",
      "S02"
    ],
    "evidence_level": "composite_illustrative",
    "note": "早读/到校取样本时刻；赶作业为合成。不得写制造迟到借口或躲避检查的详细步骤。"
  },
  {
    "id": "A07",
    "stage": "senior",
    "time_window": "10分钟课间",
    "place_type": "教室/厕所走廊",
    "activity": "趴桌补觉，或和同伴争分夺秒跑厕所；回来还没坐稳铃声又响",
    "script_seed": "下课铃没有让人放松，走廊立刻变挤；有人从厕所回来刚坐下，就发现下一节老师已经站在门口。",
    "social_mode": "crowd_incidental",
    "phone_role": "几乎没空，手机留在桌肚",
    "source_ids": [
      "S01",
      "S02"
    ],
    "evidence_level": "composite_illustrative",
    "note": "结合S01课间补觉、S02厕位紧张；不把便秘或憋便的痛苦写成搞笑梗。"
  },
  {
    "id": "A08",
    "stage": "senior",
    "time_window": "下午课间",
    "place_type": "教室/小超市",
    "activity": "快速吃东西、分零食、聊两句游戏或昨晚的剧；有人只是靠墙放空",
    "script_seed": "一人从桌肚摸出零食分给周围三四个，叮嘱“快点，别被发现”；不起眼的小事让沉闷下午亮了一下。",
    "social_mode": "nearby_peers",
    "phone_role": "偶尔偷看一眼消息，更多是低风险找乐子",
    "source_ids": [
      "S01"
    ],
    "evidence_level": "composite_illustrative",
    "note": "高中校内小超市来自S01；课堂吃零食作为合成小插曲，违规频度别夸大。"
  },
  {
    "id": "A09",
    "stage": "senior",
    "time_window": "晚自习后到熄灯前",
    "place_type": "寄宿生宿舍/洗漱间",
    "activity": "抢水龙头、泡脚、收衣服，边洗边和室友聊今天的考试和明天吃什么",
    "script_seed": "困得眼睛都睁不开，还是有人在阳台多笑两句；灯一关，寝室安静半分钟，又有人小声补一句“明天记得叫我”。",
    "social_mode": "roommates",
    "phone_role": "有的想再看会儿手机，有的只想充电睡觉",
    "source_ids": [
      "S01"
    ],
    "evidence_level": "composite_illustrative",
    "note": "寄宿；S01给出晚自习/宿舍闭门时刻，睡前细节为合成。别默认每所高中都这样。"
  },
  {
    "id": "A10",
    "stage": "senior",
    "time_window": "放学/晚自习后",
    "place_type": "走读回家路上/家里",
    "activity": "回家先吃夜宵，家长在旁问今天怎么样；想敷衍又还是挑一件事说",
    "script_seed": "“饿不饿？”比“考多少”先到；热汤端上桌，他一口气吃了半碗，才慢慢说今天换座位了。",
    "social_mode": "family",
    "phone_role": "饭桌上可能放在一旁，也可能拿来放歌",
    "source_ids": [
      "S02"
    ],
    "evidence_level": "composite_illustrative",
    "note": "走读差异。S02为走读观察；对话为合成，不预设家长必然严厉或温暖。"
  },
  {
    "id": "A11",
    "stage": "senior",
    "time_window": "晚饭后、晚自习前",
    "place_type": "校园跑道/操场边/走廊",
    "activity": "和合得来的同学绕操场慢慢走，不干什么，只吐槽卷子或吹风",
    "script_seed": "离晚自习还有十来分钟，两个人不是去背书，而是朝人少的那边晃；嘴上说“回去又得写”，脚步却很慢。",
    "social_mode": "dyad",
    "phone_role": "有时听歌，有时为了让对方说话而收起来",
    "source_ids": [
      "S01"
    ],
    "evidence_level": "composite_illustrative",
    "note": "合成解压场景，不把每段课间都写成冲突。"
  },
  {
    "id": "A12",
    "stage": "senior",
    "time_window": "模考/月考出分后",
    "place_type": "教室/食堂桌边",
    "activity": "和损友互相打趣“完蛋了”，嘴上互损，心里其实焦虑；也可能被成绩差的玩笑遮住难受",
    "script_seed": "“这下真完了。”对方回一句“没事，我陪你垫底。”两人都笑了，笑意过了又各自低头扒饭。",
    "social_mode": "close_friends",
    "phone_role": "拿来对答案或刷排名，也可能故意不看",
    "source_ids": [
      "S01",
      "S02"
    ],
    "evidence_level": "composite_illustrative",
    "note": "成绩差不等于坏人；不按排名决定人格，不写羞辱、校园霸凌当玩笑。"
  },
  {
    "id": "A13",
    "stage": "senior",
    "time_window": "某节不感兴趣的课/课间",
    "place_type": "教室角落/空教室/走廊",
    "activity": "“教室坐不下去”时短暂换地方透口气，或对着一道题发呆",
    "script_seed": "窗外有人经过，教室里声音飘成一片；他发现自己半小时只听进去两句，合上又打开同一页，想等下课去问同桌。",
    "social_mode": "solitary_or_one_peer",
    "phone_role": "可能刷题查讲解，也可能只是看时间",
    "source_ids": [
      "S01",
      "S08"
    ],
    "evidence_level": "composite_illustrative",
    "note": "S01有摆烂/坐不住式自嘲，S08支持隐性不投入；合成情节不把走神等同临床问题。"
  },
  {
    "id": "A14",
    "stage": "senior",
    "time_window": "课间/回家后用手机",
    "place_type": "教室外/卧室",
    "activity": "暗恋的小心思：想把消息发出去又删掉，最后只发一道题或一个表情",
    "script_seed": "输入框里那句“你今天是不是不开心”亮了一会儿，她想了想删掉，改成一句“数学最后题你写的啥”。",
    "social_mode": "dyad_with_uncertainty",
    "phone_role": "聊天框承载试探，不一定真发送",
    "source_ids": [],
    "evidence_level": "synthetic_requested_theme",
    "note": "纯合成、非性化青春情绪；未以特定学生为原型，不写纠缠、跟踪、交换隐私或控制对方。"
  },
  {
    "id": "A15",
    "stage": "college",
    "time_window": "早八前",
    "place_type": "宿舍/去教学楼路上",
    "activity": "翻身关闹钟、抓书包踩点；早饭变路边包子或干脆第一节课后补",
    "script_seed": "闹钟第三遍才起，室友已拎着豆浆出门；他往嘴里塞两口昨天买的面包，一边走一边确认教室在哪栋楼。",
    "social_mode": "roommate_incidental",
    "phone_role": "看课表/时间/教室通知",
    "source_ids": [
      "S19",
      "S15"
    ],
    "evidence_level": "composite_illustrative",
    "note": "早八非每校统一；S19早餐语境、S15室友轨迹差异。"
  },
  {
    "id": "A16",
    "stage": "college",
    "time_window": "选课周/课间",
    "place_type": "宿舍/教室/班级闲置群",
    "activity": "问学姐这门课点名吗、给分怎样，在群里换攻略；也可能选完才发现名字和内容两回事",
    "script_seed": "选课时只看标题以为有趣，上两次之后发现满屏名词；他边打哈欠边给同伴发消息：“你怎么不早说？”对方回：“我也刚知道。”",
    "social_mode": "class_group_or_peer_network",
    "phone_role": "情报交换、闲置群、保存课程经验",
    "source_ids": [
      "S20",
      "S08"
    ],
    "evidence_level": "composite_illustrative",
    "note": "S20为2019样本，仅取选课认知/信息互助机制；不写抢课脚本或自动化绕过。"
  },
  {
    "id": "A17",
    "stage": "college",
    "time_window": "午饭/晚饭",
    "place_type": "食堂各楼层/风味档口",
    "activity": "约饭搭子从一楼看到二楼，一个想吃清淡，一个想吃麻辣，最后各退一步或干脆分头",
    "script_seed": "“你吃不吃辣？”“微辣。”“那去那边。”绕了两分钟，一人拿了青菜鸡蛋，另一人端回红油香锅，坐下先互尝一口。",
    "social_mode": "meal_partner",
    "phone_role": "群里约人、看营业时间、代付款",
    "source_ids": [
      "S19",
      "S16",
      "S15"
    ],
    "evidence_level": "composite_illustrative",
    "note": "口味温和/重口并行；不把“饭搭子”必须升成恋爱密友。"
  },
  {
    "id": "A18",
    "stage": "college",
    "time_window": "百团大战/招新周",
    "place_type": "校园广场/学生区",
    "activity": "结伴穿展台，被跳舞、踢靶、热食或冷门社团吸引，留联系方式后犹豫加几个",
    "script_seed": "两个人本来只想凑热闹，结果各拿了一摞传单；一个被现场展示拉去试了一下，另一个在热食摊边笑他“你刚不是说不加吗”。",
    "social_mode": "clubs_and_peers",
    "phone_role": "扫码入群、问活动时间、存联系人",
    "source_ids": [
      "S21",
      "S15"
    ],
    "evidence_level": "composite_illustrative",
    "note": "取S21现场品类和S15社团社交；不保证每校组织数量、免费周边或可进入热门社团。"
  },
  {
    "id": "A19",
    "stage": "college",
    "time_window": "考试周/没课的下午",
    "place_type": "图书馆/空教室/食堂自习位",
    "activity": "找座、收书转场，碰上占座或同伴让位；坐下了先发呆再开始",
    "script_seed": "目的地一排排没空位，有人把包放在旁边；他绕去另一间空教室，刚摊开资料就收到朋友消息：“帮我占一个，马上来。”",
    "social_mode": "study_alone_with_weak_ties",
    "phone_role": "查空教室、预约、群里问有没有座",
    "source_ids": [
      "S07",
      "S10",
      "S08"
    ],
    "evidence_level": "composite_illustrative",
    "note": "占座样本含2013/2014，当前应允许预约制；不写搬走/毁坏他人物品的“反击”。"
  },
  {
    "id": "A20",
    "stage": "college",
    "time_window": "傍晚课后",
    "place_type": "篮球场/球场边",
    "activity": "一个人先投球，后来常来的同学问“差人吗”，从点头之交慢慢变球友",
    "script_seed": "前几次只在场边喝水，这次球滚到脚边，他顺手传回去；很短的一句“一起？”让当晚多打了一小时。",
    "social_mode": "activity_based_friendship",
    "phone_role": "群里约球、看天气；上场后放一边",
    "source_ids": [
      "S15"
    ],
    "evidence_level": "composite_illustrative",
    "note": "温家辉球友例子是样本对谈；朋友可因轨迹重合自然增加，不必强行热血团建。"
  },
  {
    "id": "A21",
    "stage": "college",
    "time_window": "双十一/下课回宿舍路上",
    "place_type": "校园快递点/宿舍楼",
    "activity": "在货架或临时点找件，取件码/错拿/请室友帮带饭；人一多就不想排队",
    "script_seed": "取件点全是纸箱，他低头对码找了半天；手机弹出一条“下楼拿一下外卖”，他叹口气，转身往宿舍门口走。",
    "social_mode": "roommate_errand_network",
    "phone_role": "取件码、代取、催取、转钱",
    "source_ids": [
      "S22"
    ],
    "evidence_level": "composite_illustrative",
    "note": "S22为2020疫情期样本；保留找件/帮带机制，不声称当前仍封闭管理或每个点都乱。"
  },
  {
    "id": "A22",
    "stage": "college",
    "time_window": "宿舍断电前/断网后",
    "place_type": "宿舍",
    "activity": "有人赶在断电前洗头充电，有人游戏/论文才开头；最后各用各的办法收尾",
    "script_seed": "“快没电了，谁先吹头？”走廊一下热闹；灯灭后只剩两三个亮屏，有人懒得下床，有人摸索着去刷牙。",
    "social_mode": "roommates_negotiation",
    "phone_role": "充电宝、下载资料、群聊/游戏视规则",
    "source_ids": [
      "S05"
    ],
    "evidence_level": "composite_illustrative",
    "note": "S05为厦工迎新物品/断电提醒，不是所有大学同一熄灯制度；不写违规拉线或绕过限电。"
  },
  {
    "id": "A23",
    "stage": "college",
    "time_window": "小组作业截止前",
    "place_type": "寝室/自习室/群聊",
    "activity": "有人急着推进，有人得过且过，群里一度安静；最后找合得来的人重新分工或换合作对象",
    "script_seed": "消息发出去没人回，她盯着进度表生了一会儿气，第二天还是私聊了另一个靠谱同学：“下次咱俩一组，行吗？”",
    "social_mode": "group_project_friction",
    "phone_role": "催进度、发文件、私下协商边界",
    "source_ids": [
      "S15"
    ],
    "evidence_level": "composite_illustrative",
    "note": "基于杨禾小组冲突；不塑造成所有室友/组员=恶人，冲突可有温和退出。"
  },
  {
    "id": "A24",
    "stage": "college",
    "time_window": "毕业前最后一次约饭",
    "place_type": "校门口小馆/常去档口",
    "activity": "点一份记忆里的菜，聊四年里谁总迟到、谁帮带过饭；以后也许再不会来",
    "script_seed": "菜单都熟了，还是点了那几样；有人说“以后哪有这么便宜”，笑着拍照，真正舍不得的是桌边人和当时的日子。",
    "social_mode": "graduation_friends",
    "phone_role": "合照、存店位置、发朋友圈；也可能不拍只吃",
    "source_ids": [
      "S17",
      "S18"
    ],
    "evidence_level": "composite_illustrative",
    "note": "S17致谢食物记忆、S18毕业前小吃街；此条是合成毕业场景，不保证每人都怀念食堂。"
  }
]

REAL_COLLEGE_FOOD = [
  {
    "id": "F01",
    "name": "川味酸菜鱼",
    "category": "川味/鱼",
    "venue_type": "高校食堂档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09"
    ],
    "use_note": "江苏大学后勤《餐饮服务》直接列出的推荐品种；仅确证菜名出现在该页，线下供应与价格需另查。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F02",
    "name": "螺蛳粉",
    "category": "粉面",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09",
      "S05"
    ],
    "use_note": "S09直接列“螺蛳粉”；S05迎新清单也列，证明不同校宣传中出现；气味接受度不得替学生预设。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F03",
    "name": "新桥砂锅",
    "category": "砂锅/热汤",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09"
    ],
    "use_note": "S09原文因排版呈“新桥 砂锅”；作为砂锅具体名，不代表所有学校有同名窗口。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F04",
    "name": "黄焖鸡",
    "category": "米饭快餐/锅物",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09",
      "S05"
    ],
    "use_note": "S09与S05均直接出现；盐油、份量、是否配米饭因窗口而定，数据不给评分。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F05",
    "name": "特色小炒盖浇饭",
    "category": "小炒/盖饭",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09"
    ],
    "use_note": "S09直接列；适合表达“想吃热炒又懒得挑几道菜”的一盘式选择。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F06",
    "name": "小灶台浇头面",
    "category": "面食",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09"
    ],
    "use_note": "S09直接列；面条加现浇菜码的档口形态，非统一配方。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F07",
    "name": "糖水粥铺",
    "category": "糖水/粥/甜品",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09"
    ],
    "use_note": "S09直接列；可服务想吃甜、想喝温热稀食或夜宵清淡一口的场景，不宣称养生。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F08",
    "name": "油泼面",
    "category": "面食",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09"
    ],
    "use_note": "S09直接列；热油泼香料/辣椒的浓郁口味想象属常见做法，不是该档口好评。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F09",
    "name": "兰州拉面",
    "category": "面食/汤面",
    "venue_type": "高校食堂档口/民族餐窗口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09"
    ],
    "use_note": "S09直接列；是否由回族/民族餐窗口经营、牛肉量与价格看实际，勿盲目贴标签。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F10",
    "name": "山东煎饼",
    "category": "饼类/便携主食",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09"
    ],
    "use_note": "S09直接列；与F20杂粮煎饼可相邻但别当同一种口感或同摊位。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F11",
    "name": "烧烤",
    "category": "烧烤/夜宵",
    "venue_type": "校内夜市/食堂夜宵档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_and_feature",
    "source_ids": [
      "S09",
      "S05",
      "S06"
    ],
    "use_note": "S05明确说晚上开放，S06写夏季夜市有烧烤，S09供餐至晚21:30的档口列烧烤；是品类证据，非每晚都有或每校通用。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F12",
    "name": "油炸串串",
    "category": "小吃/串类",
    "venue_type": "高校食堂档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09"
    ],
    "use_note": "S09直接列；高油小吃，与冷锅串串和烧烤分别记录，不重复计作多校样本。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F13",
    "name": "麻辣烫",
    "category": "麻辣烫/自选煮物",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_dining_directory",
    "source_ids": [
      "S09",
      "S05"
    ],
    "use_note": "两校公开品类均直接出现；辣度、汤底、丸子和蔬菜比例是玩家可调项。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F14",
    "name": "麻辣香锅",
    "category": "干锅/香锅",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_and_feature",
    "source_ids": [
      "S05",
      "S18"
    ],
    "use_note": "S05列麻辣香锅；S18受访者爱花香园麻辣香锅、与老板聊辣味。两处是可选菜品与个人叙事，不是 popularity 排名。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F15",
    "name": "瓦罐汤",
    "category": "汤品/瓦罐",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_campus_feature",
    "source_ids": [
      "S05"
    ],
    "use_note": "S05直接列；少量热汤配饭/粉的清淡选项，实际供应与口味不做保证。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F16",
    "name": "南昌拌粉",
    "category": "粉面/拌粉",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_campus_feature",
    "source_ids": [
      "S05"
    ],
    "use_note": "S05直接列；地方小吃进多层次食堂的一个具体名称。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F17",
    "name": "花甲粉",
    "category": "粉面/海鲜",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_campus_feature",
    "source_ids": [
      "S05"
    ],
    "use_note": "S05直接列；粉丝花甲汤汁口味，注意学生可能怕腥、挑花甲或预算。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F18",
    "name": "沙茶面",
    "category": "面食/闽南风味",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_campus_feature",
    "source_ids": [
      "S05"
    ],
    "use_note": "S05直接列；有沙茶酱/汤底的地域小吃，不每个学校都有。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F19",
    "name": "韩式烤肉",
    "category": "烤肉/韩餐形态",
    "venue_type": "高校食堂档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_campus_feature",
    "source_ids": [
      "S05"
    ],
    "use_note": "S05迎新清单直接出现；宣传名，实际可能是盘烤/拌饭等形态，不臆造具体服务。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F20",
    "name": "杂粮煎饼",
    "category": "饼类/便携主食",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_campus_feature",
    "source_ids": [
      "S06",
      "S05"
    ],
    "use_note": "S06列齐园负一层杂粮煎饼，S05亦列杂粮煎饼；赶早八/课后垫肚子的可携带选择。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F21",
    "name": "炸鸡馍",
    "category": "小吃/馍夹炸物",
    "venue_type": "高校食堂夏季夜市",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_campus_feature",
    "source_ids": [
      "S06"
    ],
    "use_note": "S06写今年夏天开的夜市列炸鸡馍；带季节/活动性，不能当常年固定窗口。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F22",
    "name": "冷锅串串",
    "category": "串类/夜市",
    "venue_type": "高校食堂夏季夜市",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_campus_feature",
    "source_ids": [
      "S06"
    ],
    "use_note": "S06夏季夜市直接列；与烧烤/炸鸡馍同属场景组合，不是三道必点套餐。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F23",
    "name": "鸡腿饭（紫米、西葫芦、胡萝卜、西兰花、鸡蛋）",
    "category": "轻食/搭配饭",
    "venue_type": "学生探访的朋友学校食堂",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "reported_student_meal",
    "source_ids": [
      "S19"
    ],
    "use_note": "S19写大一赵琦去朋友校点的饭：有紫米、蔬菜和鸡蛋；她评价“没有特别好吃”但羡慕选择。只归给受访语境，不是玩家学校菜单。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F24",
    "name": "牛肉饭",
    "category": "米饭快餐",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "reported_student_choice",
    "source_ids": [
      "S19"
    ],
    "use_note": "S19写学生二楼可选牛肉饭并用于减脂调整；此处只确证受访者选择，不证明肉量/价格/营养达标。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F25",
    "name": "不辣麻辣烫（多菜、鸡胸肉、荷包蛋、菌类）",
    "category": "麻辣烫的减脂向搭配",
    "venue_type": "高校食堂自选档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "reported_student_adaptation",
    "source_ids": [
      "S19"
    ],
    "use_note": "S19转述学生不辣锅、选绿叶菜/鸡胸/蛋/菌类，避开淀粉丸子和油炸不放油蘸料；是个人搭配策略，不是档口固定菜品或医学建议。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F26",
    "name": "新疆米粉",
    "category": "粉面/西域风味",
    "venue_type": "高校食堂风味档口",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "campus_reporter_memory",
    "source_ids": [
      "S18"
    ],
    "use_note": "S18记者写师大餐厅新疆米粉“汤汁足”等个人体验；属校园走笔，不作为独立测评。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F27",
    "name": "梅干菜锅盔",
    "category": "饼类/小吃",
    "venue_type": "校园周边小吃街",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "campus_reporter_memory",
    "source_ids": [
      "S18"
    ],
    "use_note": "S18写破街锅盔等小吃；外出顺路买一口、边走边吃的地方感。锅盔馅料各地不同。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F28",
    "name": "又甜又咸豆花",
    "category": "豆花/小吃",
    "venue_type": "校园周边小吃街",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "campus_reporter_memory",
    "source_ids": [
      "S18"
    ],
    "use_note": "S18同时写甜、咸豆花；可呈现南北方/个人口味并存，不引发甜咸骂战，也不保证摊点还在。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F29",
    "name": "蜂巢蛋糕",
    "category": "烘焙甜点/软糯小食",
    "venue_type": "校园周边店铺/小吃街",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "campus_reporter_memory",
    "source_ids": [
      "S18"
    ],
    "use_note": "S18写软糯蜂巢蛋糕；作为糖水之外的甜口选择，非“学生都说必吃”。",
    "taste_rating_policy": "none; let player preferences decide"
  },
  {
    "id": "F30",
    "name": "水煮肉片",
    "category": "川味/热菜",
    "venue_type": "高校食堂基础菜/自选热菜",
    "record_kind": "dish_or_adaptation_not_review",
    "evidence_level": "official_weekly_menu",
    "source_ids": [
      "S24"
    ],
    "use_note": "苏州大学后勤官网2020-01-06东区四食堂一楼历史菜单多日列“水煮肉片”；确证高校官方菜单会出现这道菜，年代较早，不保证当前供应/价格或麻辣强度。",
    "taste_rating_policy": "none; let player preferences decide"
  }
]
