# 更新日志

> 本文件面向使用者与对接方（尤其是麦麦身体）。
> 功能与配置说明见 [README](README.md)；版本号遵循只加字段、不删旧字段的兼容原则，存档 `schema_version` 仍为 `1`。

## v1.7.1（2027-01-01）

### 麦麦身体情绪联动调整

- **校园与日常事件改写心情底色，两边提示对齐**：非生理事件（课堂、学业、人际、制度、
  生活等，需 `|valence| ≥ 0.15`）向身体 `apply_emotion` 传入 `tone_delta`
  （需身体 v1.5.5+ 生效），把考试、人际这类事沉淀成半天的心情底色，并由身体 4 小时
  底色节奏与欣快/烦躁自然带动；学生读回后「心情不错 / 心情有点低」能正常触发，与
  身体报出的开心/烦躁方向一致。同时小幅附带一时情绪 `valence`（±18 内）与压力脉冲
  （±6 内），压力不会被连带顶爆。旧版身体会把 `tone_delta` 吞进 `**kwargs` 不报错，
  仍按旧字段生效。
- **生理事件不再重复扣心情**：`kind="身体"`（吃饭、熬夜、生病、吃药等）以及痛经、低血糖
  课堂异常不再写情绪增量，交给身体的睡眠、饥饿、疼痛和血糖通路自己驱动底色与压力。
- **限幅与名额保护**：底色增量单次限 `-16~+12`，单轮净增量限制在 `-26~+18` 内，避免
  多事件叠加把底色推爆；吃饭、开药申请、吃药、运动写回排在情绪之前，不再被情绪条目
  挤出 `12` 条写回上限。
- **保持不变的部分**：被私聊消息吵醒的分期起床气提示与短时情绪写回照旧，不写半天
  心情底色；未开启身体联动时，本地心情与压力逻辑完全不变。

## v1.7.0（2026-12-30）

本次新增群聊功能，所有群聊设置都放在设置页最末尾的「群聊功能」标签页里（「主动说话与要钱」页只保留私聊开口设置）。群聊总开关默认关闭，老配置升级后不手动打开，就跟原来一样只对私聊生效。

### 群聊开关与黑白名单

- **开启群聊功能**（默认关）：群聊总开关。打开后，名单允许的群会在聊天时收到她的日程现状提示（在干嘛、在哪、状态如何），给模型当背景参考，模型不一定会每句都主动汇报。
- **黑白名单**：「群名单模式」下拉选「白名单」（默认）或「黑名单」；「群号黑白名单」填群号（逗号或空格分隔）。白名单只对这些群生效，留空 = 全不放行；黑名单放行名单外的群，留空 = 全放行。
- **群聊主动发言**（默认关）：只开「开启群聊功能」不会让她主动往群里说话。想让她主动发群，需再打开「群聊主动发言」并在「主动投递群号」里填群号（群也要在黑白名单放行范围内）。只主动发普通分享和早晚安；填多个群时轮流挑一个发，不刷屏。私聊的主动分享、早晚安照旧发，频率和每日次数不受影响；问吃什么、要钱和随拍仍只在私聊发起。
- **睡觉不回复对群聊生效**（默认关）：关闭时她睡觉时群里照常可聊；打开后她睡觉时会被要求不在群里回复消息，只是不在群里说话，不影响睡眠状态。

### 睡眠与权限互动边界

- **群消息永远不吵醒她**：不管群开关和白名单怎么设置、是不是权限人发的，群消息都不会把她叫醒或改变她的睡眠、作息；只有「投递给谁（QQ 号）」的私聊能吵醒她。群里闲聊也不会改动她的日程安排。
- **权限人 =「投递给谁（QQ 号）」+「群互动管理员QQ」**：「群互动管理员QQ」可填 1 个或多个 QQ，只决定群里的权限，私聊规则不变。
- **4 个互动子开关默认全开**（每一项都要群总开关开、群过黑白名单、权限人本人发言、对应子开关开才生效）：
  - 群里收权限人的转账：权限人在群里明确转账/红包可入账（仍需「收你的转账和红包」开启）。
  - 群里绑权限人的送礼承诺：权限人答应买的东西/衣服记成礼物承诺（仍需小书桌「把你答应给她买的记成礼物」开启，衣服类还需小衣柜对应礼物开关开启）。
  - 群里计入权限人活跃统计：只把权限人的群发言算进活跃时段统计（仍需「按你的活跃时段安排主动发言」开启）。
  - 群里权限人可答外食问菜：私聊问吃什么正在等答复时，权限人可在放行群里报菜名代答；超时自动定菜后的「已经点了××」提示只出现在私聊提问处，不进群。
- **非权限群友不参与互动**：无权限群友的转账、送礼承诺、代答和发言不计入上述互动和统计；但现状提示按群名单放行，不看发言人。「对话里注入她的现状」开关关着时，群里也不注入日程现状（开启睡觉不回复时的睡觉提示除外）。在设置页保存后改动立即生效。
- 版本号：插件版本与配置版本统一为 `1.7.0`。

## v1.6.0（2026-12-29）

> 本版以远端 tag **v1.5.0**（提交 `021b7aa`）为基线，是 v1.5.0 的下一个正式版本。`_manifest.json`、`CONFIG_VERSION` 与 README 统一为 **1.6.0**，存档 `schema_version` 仍为 `1`。**配置只增不删**：新增 `[wardrobe]` 配置节（4 个可选字段，默认开启），并在 `[world]` 新增 1 个可选字段 `sync_calendar`（默认 `false`），不删除或改名任何旧字段键名。`[world].major` 默认值由 `""` 改为 `"自动"`，两者在 `choose_major` 中同义，旧配置里的 `""` 与表外手填专业继续兼容。

### 新增小衣柜：校服、常服、睡衣分夏冬

- **衣物池与衣柜**：新建纯逻辑模块 `sim/wardrobe.py`，内置 **23 款**衣物（校服 6、常服 10、睡衣 7），初始衣柜自带 6 件（夏冬 × 校服/常服/睡衣各 1 件），单类上限 5 件、衣柜常规上限 24 件（满柜全是你送的礼物时允许略超，不丢你的礼物）。
- **衣柜位置与换装边界**：大学/中学住校生衣柜在宿舍，中学走读生在家里。只有人回到衣柜所在地且醒着（非睡觉时段）才会翻衣柜换装、自己买衣或拆衣服礼物；刚建账 `wearing` 为空时即使人不在收纳地也先补一套当前穿着，之后人在外绝不换装。身上穿的跟身走，普通现状提示新增一行 `穿着：…`（你送的衣服标「你送的XX」，照常受 `inject_hints` 开关与普通趋势节流约束）。
- **穿什么规则**：
  - **初高中**：教学日（按教学日历判定，排除寒暑假与节假日）**16 点前**穿校服；16 点后放学回到收纳地换常服，周末/假期也穿常服；晚上 **21 点后**回到收纳地换睡衣，睡着后不换。
  - **大学**：平时穿常服不强制校服，晚上 21 点后回宿舍换睡衣。
  - **季节**：5–9 月穿夏装、11–3 月穿冬装；4 月和 10 月为过渡月，身上不强切季节（身上还穿上一季），买衣则提前按下一季备货。
- **自购闭环（复用零花钱账本）**：优先级为当季刚需缺货 > 初高中当季校服仅 1 套时添换洗备用 > 换季过渡月添常服 > 零花钱宽裕添新（含少量睡衣）。5 天冷却、每周自购上限 1 件（送礼不占额度），另受外拍概率闸与自由时段约束。报价、扣款与拦截直接复用 `stuff` 的 `quote_purchase` / `pay_for` / `commit_caution`；判 `danger` 时不扣款，只记入心愿单并产生「只是想买没买」的分享事实。自购运行条件同时要求 `[stuff].enabled` 开启（关掉小书桌总开关后自购与零花钱账本一起停下，自动换装不受影响）。扣款前先核对柜内已有同款直接跳过；若扣款后入柜仍返回未存入，调新增的 `stuff_mod.refund_for` 将零花钱与饭钱差额原额退回，杜绝吞钱；`commit_buy` 以 `not res.get("stored")` 判定未入柜。日常换装不主动分享，买到新衣或收到你送的衣才进 `stuff` 分享队列（`voice/share.py` 补了新衣服提示约束：区分已买/已收到和只是想买，并标明是不是你送的）。
- **衣服送礼承诺**：`stuff.match_gift_promise` / `commit_promise` 支持衣物池（`cl:` 前缀、`kind="clothes"`，延迟导入避免循环引用）。在目标私聊明确说「给你买套睡衣」「送你件羽绒服」等，且 `[stuff]` 与 `[wardrobe]` 两侧的 `enabled`、`gift_bind_enabled` 都开着时挂账；`match_gift_promise` 新增 `allow_clothes` 参数，衣柜礼物开关关闭时在匹配阶段直接排除衣物池（含衣物心愿与「那个」指代），不会把同一句话里的摆件/零食承诺一并漏掉。到期由 `_maybe_stuff` 统一的 `due_promises` 循环拆包（不与同批摆件/零食礼物抢包裹），入柜标为礼物来源且不扣她的钱；`commit_gift` 清理了 `allow_extra=True` 下不可达的重复兜底分支，满柜全是礼物时也照常入柜不丢件。自购普通同款遇到你送的礼物版会替换成礼物版；已是礼物版时再多存一件。

### 问吃什么：5 分钟未应答进入自动自选，并持续 10 分钟提示「已经点了xxx」

- **修复的问题**：原先 5 分钟没回就超时自选并清掉 `pending`，普通趋势只注「在吃/刚才」，还受 `inject_hints` 与普通趋势节流限制；模型后续触发时上下文只剩她自己那句问吃什么，容易自己替用户回答，或顺着晚到的回复改口。
- **触发与等待**：只在这顿饭本打算去校外小店换口味时（抓起就走早餐除外），在主动发言总开关、`meal_ask_enabled`（默认开）、`meal_ask_chance`（默认 0.65）与原有发言门槛都通过时才开口问。问出后进入等待状态（`pending.status == "asked"`），`_tick_once` 在仍等待时直接返回、不推进后续时段。收到有效菜名或「随便/你定」写入 `decision`，下一拍立即 `finish` 并入队立即结算、恢复日程推进。等了约 2～3 分钟（120–180 秒）没回轻催一次（只催一次），优先模型现场生成，模型不可用或校验不过退回固定短句兜底。
- **超时自选与真实菜名绑定**（`sim/meal_dialogue.py`、`plugin.py`、`sim/physiology.py`）：
  - 满 5 分钟未回或离饭点结束不足 6 分钟超时后，调 `set_self_choice_preference` 把日程生成的计划菜写入本顿 `preference`（`source="self_timeout"`），`finish` 落盘 `last.finished_at`，随即入队立即结算这顿。
  - `physiology._meal` 把 `preferred` 传给 `plan_meal(preferred=...)` 作参考，且只有 `source == "user"` 才在事件 meta 写 `recommendation` / `followed_recommendation`（超时自选不冒充用户推荐）。结算后 `note_settled_meal` 把真实吃掉的菜名回写到 `last.actual_dish`。
  - 新增 `unanswered_note(state, now_ts, stream_id="")`：仅当 `outcome` 为超时自选（`waited_five_minutes_self_choice` / `slot_ending_self_choice`）、距今在 10 分钟窗口内（`UNANSWERED_NOTE_SECONDS = 600`）、且请求注入的会话与当时被问私聊一致时返回：`（你刚询问了推荐吃什么，对方没有回应你，已经点了xxx，就按这个吃了。）`（`xxx` 优先取 `actual_dish`，未结算落盘前回退 `dish`）。窗口内对方晚回复不撤销提示也不改这顿已定的菜。超时前已回复、未真正问出口（`offer_not_confirmed` / 发送失败）、等待中或超过 10 分钟均不注入。
  - `inject_planner_trend` 与 `inject_replyer_trend` 都拼上这条提示，不受 `inject_hints` 开关与普通趋势 10 分钟节流拦截，但仍受 `_hint_streams()` 会话名单与同源 `stream_id` 校验约束（不串群、不串别的私聊）；无需销账，到点自然失效。

### 配置页分页与大学专业下拉扩充

- **新增 `[wardrobe]` 配置节**：`enabled=true`（小衣柜总开关）、`auto_change=true`（自动换装）、`buy_enabled=true`（用零花钱买新衣）、`gift_bind_enabled=true`（衣服送礼绑定，需与 `[stuff]` 的对应开关同开）。
- **大学专业下拉框与 36 专业课表**：`world.major` 在设置页改为下拉框（Schema 同时设 `type="select"` 与 `ui_type="select"`，宿主前端按 `ui_type` 渲染下拉控件），共 37 项 = `自动` + 36 个内置专业。在原 21 个基础上新增 15 个：电气工程及其自动化、土木工程、自动化、数据科学与大数据技术、物理学、生物科学、历史学、哲学、日语、教育学、工商管理、中医学、数字媒体艺术、环境工程、统计学。`MAJORS` 按信息类工科 → 其他工科与建筑 → 理科 → 医药 → 文法语言传媒 → 教育心理经管 → 艺术设计 **7 个大类顺序聚排**，每个新专业补了人设关键词映射与 6 门专属专业课，并补齐此前漏配的 `音乐学`、`天文学` 专业课表——至此 36 个专业全部有专属专业课池。底层配置类型仍为 `str`（不用 `Literal` 锁死），旧配置手填表外专业或空串均可正常通过校验；`persona_start.choose_major` 把 `"自动"` 与 `""` 同视为未指定（人设现读专业优先，其次关键词/种子分配）。
- **设置页 6 标签页分页（宿主原生 `layout.type = "tabs"`）**：`plugin.py` 覆写 `build_config_schema`（宿主实例 `get_webui_config_schema` 默认走该类方法，类级/实例级均生效），把 12 个原配置节、86 个字段排成 6 个顶部标签页：基础设定（11 字段）、作息与睡觉（10）、主动说话与要钱（21）、小书桌与衣柜（9）、联动与扩展（20）、模型与高级（15），共 16 张分组卡。`voice`（21 字段）拆为 4 张短卡，`online` 拆出默认折叠的外部接口卡，`rhythm` 与 `engine`、`plugin` 默认折叠；每张卡配短中文说明，`rhythm` 卡片不再直接带出 6 行类 docstring。**只改展示分组，分组块的 `section["name"]` 仍是原 TOML 节名，保存时写回原节、不产生新 TOML 表**；未列入分组表的新增字段会自动并入该节第一张卡，未列入分组表的新增配置节会自动收进末页（修复了新节被误标已分配导致不进任何 tab 的兜底逻辑问题）。`config.py` 字段定义与 `CONFIG_VERSION` 结构未因分页变动。

### 学期与真实日期同步开关（`[world].sync_calendar`，默认关闭）

- **默认关闭保护旧档升级**：`config.py` `WorldSection.sync_calendar: bool = False`；`core/calendar.py` 新增模块级运行时旗标 `_SYNC_CALENDAR = False`（纯函数层默认 False，直接调用旧规则函数不受插件配置默认值影响）与 `set_sync_calendar` / `sync_calendar_enabled`。关闭时 `autumn_start` / `spring_start` / `semester_start_for` / `holiday_name` / `holiday_phase` / `advance_day` 全部走原有规则分支，`semester_start_for` 秋季 9 月第一个周一、春季 3 月第一个周一、寒假 1 月 25 日起 35 天均原样保留，旧档升级后学期、周次与起始日完全不变。
- **同步模式校历（开启后生效）**：
  - 秋季开学 `autumn_start` 改用 `sync_autumn_start`：9 月 1 日开学，逢周六顺延到 9 月 3 日周一，逢周日顺延到 9 月 2 日周一（如 2026 年 9 月 1 日周二即开学）。
  - 寒假与春节绑定：新增 `winter_vacation_begin(year)` 与 `_winter_vacation_span(year)`，春节在农历表内时寒假从**正月初一前 14 天**开始、放到 `spring_start` 前一天；春季开学 `spring_start` 改用 `sync_spring_start`：**元宵节（初一+14 天）之后的第一个周一**（2027 春节 2/6 → 寒假 1/23～2/21、2/22 开学；2026 春节 2/17 → 寒假 2/3～3/8、3/9 开学）。农历新年表 `_LUNAR_NEW_YEAR` 覆盖 2024–2037 年，表外年份自动回退原固定规则。
  - `holiday_name` 与 `holiday_phase` 在同步分支按 `_winter_vacation_span` 判定寒假起止与 rest/cny/winddown 阶段（winddown 仍从初六起并夹紧到 begin）；`rhythm.py` `_vacation_index` 与 `_holiday_wind_progress` 里两处 `date(year, 1, 25)` 硬编码改为调用 `winter_vacation_begin`（关闭开关时返回值不变）。暑假仍为 7 月 10 日起 50 天，法定节假日 `_FIXED_HOLIDAYS` 保持原固定表。
  - `semester_start_for` 同步分支：秋季开学后返回当年秋季起点；春季开学后（且早于秋季开学）返回当年春季起点；1 月初至春季开学前的寒假窗口返回上一年秋季起点（寒假归属刚结束的上学期）。
- **学期/周次对齐与推进（保留学段年级）**：新增 `calendar.sync_career_to_date(state, today)`：开关未开返回 False 且不改字段；开启时保留 `career.stage` 与 `career.grade`（夹到该学段 `1..max_grade`），按学期起点月份（>=7 月为上学期 `half=1`，否则下学期 `half=2`）写累计学期 `term = min(max_grade*2, (g-1)*2 + half)`，保证 `career.grade` 与 `term` 奇偶自洽（`label` 与 `semester_label` 一致）；`semester_start` 写入真实学期起点，按 `(today - start).days` 算 `day_no`（封顶 `total_weeks*7`）与 `week_no`（封顶 `total_weeks` 20，寒假内封顶第 20 周）。跨学年不自动升年级（遵循保留当前年级口径）。`exam_dates` 本就基于 `career.semester_start` 推算，起点对齐后考试周随之对齐。
- **推进、补算与引擎接入**：`advance_day(state, day=None)` 在 `_SYNC_CALENDAR` 下走 `_advance_day_synced`（推进到被结算日 `day` 的次日并对齐，学期切换只切同年级上/下学期，不执行满 20 周 `term+1` 升年级逻辑，仍输出进入学期/周/考试/放假/周六补课 notes）。`engine.py` 新增 `_sync_calendar_from_cfg`（按 `_cfg_branch(self.cfg, "world", "sync_calendar", False)` 注入模块旗标），在 `catch_up`（含未推进早退、deferred 外食早退与正常收尾三处）、`settlement`、`_ensure_career` 接入；`_day_settle` 调 `advance_day(self.state, day)` 把日结日期传入，避免离线补算多天前先把 `career` 拉到终点导致超推；同步开启时 `_ensure_career` 改走 `sync_career_to_date`，不再执行旧逻辑用 `term` 反推覆盖 `grade`（顺带消除大学 `grade=4` 被 `min(3, ...)` 压成 3 的问题）。
- **插件生命周期与热更新生效**：`plugin.py` 新增 `_sync_calendar_now(save=False)`，在 `_ensure_world`（`on_load`）、`on_config_update`（同步更新宿主热重载后 `world.cfg` 与 `world.engine.cfg` 引用、按需清 `_week_cache`）、`reset_world` 中调用；开启且 `career` 有变化时立即 `_save()` 落盘，关闭时不改 `career`（已对齐的位置直接交给原 20 周自由推进继续滚）。`_new_state` 在 `apply_new_student` 及起始日写入后按开关状态设旗标，开启时立即对齐 `st.career`（保留刚生成的学段年级）。`sync_calendar` 自动收纳进「基础设定 → 世界设定（开局）」卡（该组 `names=None`），配置字段总数由 85 增至 **86**（基础设定页 10 → 11）。

### 桌面小垃圾新增 39 款「AI 周边」（12 模型娘 + 橘子萨卡班甲鱼）

- **池子与规格**：`sim/stuff.py` 保留原 **26 款**通用小玩意不动（key、价格、`TRINKETS[:26]` 顺序均不变），在其后追加 **39 款** AI 周边，总池由 26 款扩到 **65 款**。角色共 13 个：GPT龙娘、Claude娘（ZipZipPipe 原设款）、Gemini猫娘、鲸鱼娘（DeepSeek）、Kimi娘、千问大小姐、GLM狐耳娘、Llama羊驼娘、豆包娘、文心一言娘、Grok娘、MiniMax娘，以及麦麦官方吉祥物**橘子萨卡班甲鱼**（橘色圆身白肚皮、头顶一根绿柄两片绿叶）。每个角色固定出手办（18.9～20.9 元）、吧唧（6.5～6.9 元）、亚克力平面挂件/钥匙扣（10.9～12.9 元）三款，`Trinket` 新增 `form` 与 `appearance` 两个带默认值字段，周边一律 `blind=False`（不做盲盒）。不新增任何配置字段，配置总数仍为 86。
- **纯文字外观描述，不打包原图**：周边不携带也不分发任何参考立绘文件，只在 `appearance` 里存自行概括的角色外观文字（发型发色、服装配色、标志性小物；模型娘外观参考社区 ZipZipPipe 同人原设的非商业文字约定，其中明确标协议的为 CC BY-NC-SA 4.0）。`trinket_photo_prompt(item)` 把 `appearance` 按形态包装成可直接喂给绘图模型的纯文字 prompt：吧唧写 58mm 圆形马口铁徽章、金属包边微反光；亚克力写双面夹层亚克力平面挂件、银色小珠链、轮廓切割透光；手办写 Q 版 PVC 涂装小手办、圆形小底座摆木质书桌角，均补近景特写、柔和自然光、背景虚化与无水印/无多余文字标签。
- **送礼承诺精确到形态**：`keywords` 不用裸「手办」「吧唧」「亚克力」「挂件」，也不给豆包娘放裸「豆包」（防「给你买个豆包吃」误绑玩偶），而是放角色别名加各形态的交叉词（手办/的手办/Q版手办；吧唧/的吧唧/徽章/的徽章；亚克力挂件/的亚克力挂件/亚克力/的亚克力/挂件/的挂件/钥匙扣/的钥匙扣），保证「给你买个千问的吧唧」「送你枚萨卡班甲鱼的钥匙扣」这类带「的」的短句最长词打分压过裸角色名、准确命中对应形态，裸角色名默认落该角色第一款（手办）。价格仍走原有零花钱/饭钱安全线规则。
- **周边实物特写接随拍生图（复用 planner 通道，需 `[photo].enabled=true` 且绘图插件在线）**：
  - `commit_trinket` 与 `commit_promise` 在周边摆件**真正上桌**（非盲袋未中/非桌面已有同款收抽屉）时，在 `state.recent` 事件 `meta` 里打 `photo_trinket`（周边 key）与 `stuff_talk_id`（对应说话队列 id）；非周边摆件不加该标记。
  - `plugin.py` 的 `_photo_impulse` 在常规事件池之外，额外从 `stuff.recent_photo_trinkets(state, now)` 取最近 **60 分钟**内刚上桌的周边事件一起交给 `drawing_bridge.pick_photo_event`（新增对 `meta.photo_trinket` 识别，返回 `trinket:<key>` 场景标识；`build_prompt` 对 `trinket:` 前缀直接调 `trinket_photo_prompt` 返回 `(prompt, False)`）。
  - 周边随拍走独立分支：固定 `is_selfie=False`（不受 `selfie_chance` 影响、不画她自己），`fact` 内嵌完整外观特写 prompt，`hint` 明确要求 planner 调绘图聊天工具 `draw` 时**直接以「画面特写描述」里的文字为准**、保留外观特征与配色材质、不要只写商品名或改造型；权重取 `max(threshold+0.08, 0.68)`，`ref_id` 记对应 `stuff_talk_id`。
  - 防双发：`_maybe_speak` 合并随拍时同时认 `stuff` 且 `ref_id` 相同的原有说话冲动，把权重并入该随拍项；`_note_offered_impulse` 对带 `ref_id` 的随拍趋势先 `stuff.mark_talked` 销掉对应文字分享队列再记照片账本，确保一件事只递一条趋势。没开 `[photo].enabled` 或绘图插件不在线时，周边照常只走原有文字分享。

### 测试

- 新增 `tests/test_wardrobe.py`（季节与过渡月、三类夏冬覆盖、场景/收纳地/睡着换装边界、初次人不在收纳地补初始穿着而之后人在外不换、节假日教学日判定、校服换洗备用与 5 天冷却/周上限、大学不强制校服、零花钱扣款与 `danger` 拦截进心愿、衣服承诺匹配/否定/试探/心愿指代/混批同拆、穿着摘要与 `trend_texts`、新衣服分享校验、开关与位置约束、关 `[stuff].enabled` 停自购/扣款前防重/入柜失败退款回滚、关衣服礼物匹配不吞同句摆件、`allow_extra` 满柜全礼物不丢件）。
- 新增 `tests/test_meal_unanswered.py`（等待期不提示、回复菜或委托后结束等待不提示、超时自选写入 `self_timeout` 偏好并经 `actual_dish` 绑定实际菜、不误标 `recommendation` meta、「已经点了xxx」模板逐字断言、关 `inject_hints` 与节流下 planner/replyer 仍注入、超时后晚回菜名不改菜不撤提示、满 10 分钟失效、异流不注入）；`test_meal_dialogue.py` 同步超时自选偏好断言。
- 新增 `tests/test_config_tabs.py`（6 标签页标题与顺序、分组归属唯一、`shown` 与 `sections` 双向集合相等（含未来新配置节兜底进 tab）、86 个 `(原 TOML 节名, 字段名)` 对不重不漏、短说明与默认折叠、`world.major` 为 `type`/`ui_type` 双 select）；新增 `tests/test_sync_calendar.py`（7 个用例：配置默认 False、旗标关闭保持旧校历、9/1 周末顺延与 2026/2027 春节联动寒假及收心阶段、春节表外年份回退、保留年级切上下学期与寒假周次封顶/大学 grade=4 不压缩、日结跨季不升年级、引擎开关关闭/开启补算与热重载 `_sync_calendar_now` 保存语义）；扩展 `test_persona_start.py`（`"自动"` 专业语义、36 个专业均有专属课表、15 个新专业关键词映射）；`test_activity_rhythm.py` 版本断言升至 `"1.6.0"`。
- 新增 `tests/test_trinket_merch.py`（7 个用例：原 26 款保持前序不变 + 13 角色 × 3 形态共 65 款池结构与唯一性、三形态 prompt 材质词与 `appearance` 嵌入、送礼交叉词精确到形态/带「的钥匙扣」匹配/「买个豆包吃」与否定句不误绑、上桌事件 `photo_trinket` 标记与普通摆件不打标及 60 分钟窗口过滤、`pick_photo_event`/`build_prompt` 的 `trinket:` 分支强制非自拍、`_photo_impulse` 在 `selfie_chance=100` 下仍非自拍且完整外观文字进入趋势、`_maybe_speak` 合并同 `ref_id` 说话冲动后单条递交且 `mark_talked` 销账与照片账本记一次）。全量 `pytest` **1100 passed**，`tools/verify-plugin.ps1 -PluginDir plugin/maibot-mai-student` 自检 **ALL GREEN**（宿主 Python 编译 113 个 py 文件、独立导入 12 模块、宿主真实 SDK 校验 `CONFIG_OK`、manifest `version=1.6.0`）；另实测宿主真实 SDK 环境 `build_config_schema()` 返回 6 页 tabs 与全部 86 个字段、`world.sync_calendar` 在该分组内且默认 `false`，36 个内置专业 `course_for` 抽样专业课占比均在约 57%–60% 区间。

## v1.5.0（2026-12-28）

> 本版以 GitHub 已发布正式版 **v1.4.0**（tag 与 Release `v1.4.0 · 吃饭推荐修复-起床气` 均已发布，对应提交 `27a2cc8`）为基线，是 v1.4.0 的下一个版本。版本号与 `CONFIG_VERSION` 统一为 **1.5.0**，存档 `schema_version` 仍为 `1`。**配置只增不删**：`[voice]` 新增 2 个可选字段、新增 `[stuff]` 配置节（5 个可选字段，共 7 个新字段，旧 config.toml 自动补默认值），没有删除或改名任何旧字段。

### 主动早晚安问候

- **补上的空白**：此前主动说话冲动只有事件、线程进度、社交愿望、状态与随拍五类，没有「刚起床 / 准备睡了」的作息节点冲动；而默认 `start_hour=7`、课堂免打扰与 `adaptive_rhythm` 抽样又天然压住清晨，`slot_kind == "sleep"` 和 `end_hour` 又压住睡前，导致早晚安几乎只能靠用户先开口。
- **怎么触发**（新增纯逻辑模块 `voice/greeting.py`）：
  - **早安**：从当天真实日程 `wake` 格起点（拿不到再退 `rhythm.wake` / `bounds.wake` / 06:50+浮动）起算，落在 `greeting_window_minutes`（默认 **45** 分钟，15–120）窗口内，且当前不在睡觉。
  - **晚安**：从当晚预计入睡时刻 `bounds.bedtime`（含模型 20:00 后定的入睡点，可跨零点）前 `window` 分钟到前 **5 分钟**之间触发；跨零点后那一小段由 `night_bounds()` 取昨夜 `bounds.bedtime` 配今天 `bounds.awake_until`，只对仍处于 `awake_until` 内未睡的时段生效，避免把凌晨当成新的一天又道一遍或因新一天 `bedtime` 不同而提前关窗。
  - **账本去重**：记在 `state.evolution["greeting_ledger"]`（`{"date", "done": [...]}`），随 `_save()` 落盘，重启不重复；晚安按「哪一晚」算日期键（凌晨 3 点前归前一晚），跨零点续窗也不会重发。
- **门槛与抽样**：
  - `share.gate()` 新增关键字参数 `ignore_hours: bool = False`（默认 False，原有调用与测试行为不变）；早晚安传 `ignore_hours=True`，只跳过 `start_hour`/`end_hour` 硬卡，**睡着、`quiet_in_class`、每日主动上限 `daily_limit`、最短间隔 `min_gap_minutes` 照守**，同时仍过 `proactive_enabled` 总开关、`_attempt_ready` 冷却和正在商量外食的避让（`meal_dialogue.pending`）。
  - 早晚安**不走 `adaptive_rhythm` 抽样**——清晨对方还没活跃不该把她道早安的机会抽掉。
- **文案生成（不写死台词）**：首选走 `_trigger_planner_speech` 递给 planner（对宿主直接传 `intent="greeting"`，宿主只校验 `intent` 非空、会把首行原样给 planner；reason 为「早上刚起床/差不多准备睡 + 道早安/晚安趋势 + 说不说怎么说由你判断」）；planner 通道不可用或未开时退回 `share.decide` 由插件 LLM 现场写短句（prompt 口径 **2–40 字**，`accept` 对 `kind="greeting"` 长度校验为 **2–45 字**留余量，允许「早安」这类两字回复）。只有 LLM 也没开/不可用时才退回 `fallback()` 的极短兜底词「早安」「晚安」。planner 接走后记一次账本；直发路径只在**发出去**或**模型明确判断 `send=false`** 时记当日账本，纯调用/发送异常不烧当天机会，靠 `_last_attempt_at` 最短间隔冷却后在剩余窗口内再试，不会每分钟刷屏。
- **接入位置**：`plugin.py` 新增 `_maybe_greet(now)`，在 `_tick_once` 里先于 `_maybe_speak` 调用；本轮处理了问候就直接返回（同一拍不再叠加普通主动发言或要钱消息）。`_trigger_planner_speech` 只对 `photo` 映射 `intent="share"`，`greeting` 保持原类型名。
- **新增配置**（`[voice]` 节，旧配置自动补默认值）：
  - `greeting_enabled: bool = true`（主动道早安和晚安）；
  - `greeting_window_minutes: int = 45`（早晚安窗口时长，15–120 分钟）。

### 书桌小角落、宿舍/家里零食抽屉、零花钱拆分与送礼绑定（B 方案）

- **按真实住处收纳的边界（大学宿舍上床下桌）**：新增纯逻辑模块 `sim/stuff.py`（状态全部挂在 `state.evolution["stuff_ledger"]`，不动存档 `schema_version`）。摆件、小垃圾和抽屉零食**固定放在她的床位书桌旁**，而不是跟身或只放家里：
  - **归属地判据**（新增纯函数 `desk_place_kind(state, cfg=None) -> "dorm"|"home"`）：大学全日制各难度均为 `"dorm"`（四人间上床下桌，东西在宿舍床位书桌与桌下抽屉/零食柜）；中学住宿生（`clock.is_boarding` 为真，困难档）为 `"dorm"`；中学走读生（简单/普通档）为 `"home"`（家里书桌）。
  - **在场判据**（`plugin.py` 的 `_home_status` 方法名与 `(bool, loc, life_kind)` 三元组签名保留以兼容既有测试桩，内部判据改为收纳地）：`current.location` 必须等于目标收纳地（`"宿舍"` 或 `"家"`）且 `kind != "sleep"`，异常 fail-closed 返回 False。买/吃/补货/拆礼物还要求当前时段 `kind` 在 `free`/`rest`（`summary_text` 对 `sleep`/`class`/`study`/`exam` 一律返回空）。
  - **不串场效果**：大学生在教室/图书馆/食堂/操场/教学楼/校外/路上，或放假在家但东西留在宿舍时，均**不吃零食、不摆不换桌面、不拆礼物**，主动说话候选里的 `stuff` 冲动在 `_maybe_speak` 被过滤，`trend.trend_texts` 只在 `now_view` 带 `stuff_note` 时渲染一行「手边：…」（不带该键时输出与原版逐字一致）。过期清理与生活费到账后的零花钱划拨不受位置限制，但过期提示只有她回到收纳地才进事件和趋势。
  - **文案场景同步**：`commit_trinket`/`commit_restock`/`commit_eat`/`commit_promise`/`flush_expired_pending`/`summary_text` 均新增关键字参数 `place_label: str = "家"`（默认与旧测试直接调用兼容），宿舍场景写「在宿舍」「宿舍床位书桌角」「宿舍桌下零食柜」，不再嘴上说「在家」人其实在宿舍。原 `is_home_location(location)` 纯函数保留。
- **桌面小角落（26 款通用无外部 IP 小垃圾）**：单价大多 **6.5–15 元**（卡皮巴拉小木鱼、发财小麻将、慢回弹捏捏、石膏小猫、手帐胶带、咕卡、答案之书、积木盆栽、小夜灯等，含 2 款盲盒/盲袋）。在家空闲时按分钟概率动念，**3 天购买冷却 + 每周自动下单最多 2 次**；桌上最多 **5 件**，满员摆新优先把最旧的非 `user_gift` 物品收进 `stash`（上限 20 条，你送的尽量留桌面）；盲袋盲盒约 **22%** 概率拆到普通非心仪款直接收抽屉并生成低一点权重的事实趋势。
- **抽屉零食柜（20 种，全部预绑身体可选精确英文 key）**：20 个 `food_key` 均在本机身体插件 `body/food.py` 的 `FOODS` 中离线核实存在且 `selectable=True`（如 `Bread`、`ChiffonCake`、`PotatoChips`、`Seaweed`、`Soda`、`IcedTea`），避免中文名被身体解析成水或鸡蛋或整包拒收。库存 `< 5` 包且距上次补货 `>= 3` 天补一批（3–6 件、总价控制在约 26 元内）；吃零食只在她在书桌旁（宿舍或家）空闲时段，每天最多 `daily_snack_limit`（默认 **2 次**，0–6）且间隔 **2 小时以上**，越饿越想吃解馋的、压力大偏好甜薯片、21 点后饮料权重降到 0.25 倍，并按食物保质期（10–120 天）合并批次清过期。
  - **投喂确认后才扣库存**：先纯函数 `plan_eat` 不改账 → 插件 `_stuff_eat` 调 `bridge.write([{"op":"log_meal","items":[英文key],"meal_kind":"snack"|"drink","portion":...,"request_id":每次唯一}])` → 回执 `ok=True` 且 `accepted is not False` 才 `commit_eat` 扣库存、记事件与 `talk` 事实。身体在线但明确拒收/异常时不扣库存不动钱，并记 `last_eat_fail_at` 冷却 2 小时避免反复敲接口；身体不在线（`available() == False` 或 `NullBridge`）走本地轻量降级入账（小幅 `hunger -0.07`）。
- **零花钱与生活费拆分 + 危险消费硬闸**：
  - 原 `needs.money` 继续担任吃饭/日常开销生活费（引擎发 1800 元/30 天、扣饭钱、收转账红包、`money_ask` 阈值判断全部不改，不影响既有基线测试）。`maintenance` 首次初始化按 `pocket_ratio`（默认 **0.25**）从当前 `needs.money` 划一笔进 `stuff_ledger.pocket`（`split_done` 保证只拆一次：如 800 拆成 600 吃饭钱 + 200 零花钱，钱只搬运不增发）；之后周期划拨改由**本轮引擎实际发放笔数 `allowance_grants`** 驱动（`_tick_once` 统计本轮 `world.tick` 返回 `result.notes` 中「生活费到账」条数，含 deferred 放行后的第二次 tick 累加），不再按 `day_no % 30` 猜发钱日（旧写法会因 `_day_settle` 先 +1800 再 `advance_day` 的时序提前 24 小时搬旧饭钱并记死 `last_pocket_topup_day`）；`grants > 0` 且非首次初始化当拍（`not initialized_now`，防老存档 `day_no=30` 首拍或首拆恰逢发钱日时双重划拨）才从 `needs.money` 按 `min(1800 * pocket_ratio, pocket_cap - pocket, meal)` 搬运，最多 `min(grants, 12)` 次，受 `pocket_cap`（默认 **400 元**）封顶。
  - `quote_purchase`：优先扣零花钱，差额动用 `needs.money`。`use_meal == 0` 为 `safe`；动用饭钱但剩余饭钱 `meal_after >= max(45, 距下次发钱天数 * 15)` 为 `tight`（允许下单并在事实里写明动了一点饭钱要省着花）；低于该安全线为 `danger`。**`danger` 绝不调用 `pay_for` 扣款下单**，只调 `commit_caution` 把物品写入 `wants`（最多 3 条）并每天最多生成一条带「根本没下单、零花钱和饭钱现状、真买危险」事实的 `caution_` 趋势；`summary_text` 在她处于书桌旁时也会把未买心愿与当前零花钱余额作为预算提醒一起递给 LLM。
- **你答应给她买的 → 标记礼物来源**：独立 OBSERVE 钩子 `record_stuff_gift_promise`（`chat.receive.after_process`，只监听指定私聊与目标 QQ：配了 `target_qq` 时 `chat_type` 非空且非 `"private"` 直接拒、`sender_id` 为空或不在 `parse_qqs(target_qq)` 内直接拒；不受 `money_gift_enabled` 开关影响，不在钩子里自动插话）。`match_gift_promise` 纯规则匹配：排除否定/反悔词、疑问反问词（含 `好不好/怎么样/行不行/要不要/考虑`）、过去式已买前缀（`_PAST_PROMISE_RE`：昨天/前天/上次/上周/之前/上个月等 10 字内带「给你买/送你/我给你买」）与已收货追问词（「收到了/收到没/还喜欢/还在用/用完了」），**只认她 `wants` 心愿 + 内置 26 款摆件与 20 种零食品关键词（池外奶茶/冰美式/瓶装水等不自动绑定）**，支持「就给你买那个吧」关联最近心愿；命中后 `add_promise` 去重（24 小时消息指纹 + 未收货同款去重，并把该项从 `wants` 摘掉防她自己重复买），`due_at` 定在 **2–6 小时**后。到期且她回到书桌所在收纳地（宿舍或家里）醒着时 `commit_promise` 摆上桌面（`source="user_gift"`、`source_label="你答应给我买的"`，手边摘要显示「你送的XX」）或放进零食柜（`from_user=True`，之后 `commit_eat` 事实写明「是你买的」），**全程不扣她的零花钱和饭钱**。自己买/投喂/收到礼物的分享冲动统一走 `kind="stuff"`，在 `_trigger_planner_speech` 对宿主映射 `intent="share"`，`share.build_prompt` 对 `stuff` 明确要求「绝不能把没下单写成已经买了」，`share.accept` 沿用既有硬校验，`fallback` 只照实转述事实短句；`_note_offered_impulse` 与 `_note_said` 调 `mark_talked` 保证不重复翻同一件事。
  - **`talk` 事实时效与判不发销账**：`_queue_talk` 写入 `ttl` 字段，`pending_talks` 按 `age > ttl` 或 `age < -300`（容 5 分钟时钟回拨）过滤；吃零食/补货/摆件/拆礼物等即时小事默认 `ttl=7200s`（**2 小时**），「只是想买没下单」心愿纠结 `commit_caution` 传 `ttl_sec=21600`（**6 小时**），不再统一 24 小时导致次日早上冒出「刚吃了一包」。`_maybe_speak` 中 `share.decide` 返回 `None`（模型判 `send=false`；LLM 异常仍走非空 `fallback` 不会误销账）且 `impulse.kind == "stuff"` 时立即 `mark_talked` 并 `_save()`，不再隔天重试。
- **新增配置**（`[stuff]` 节，旧配置自动补默认值，`__ui_label__` 为「桌面小物与零食」）：
  - `enabled: bool = true`（书桌小角落和零食抽屉总开关）；
  - `pocket_ratio: float = 0.25`（零花钱占生活费比例，0–0.5）；
  - `pocket_cap: float = 400.0`（零花钱攒满上限，50–1000 元）；
  - `daily_snack_limit: int = 2`（在书桌旁一天最多拆几次抽屉零食，0–6）；
  - `gift_bind_enabled: bool = true`（把你答应给她买的记成礼物）。

### 收钱回话去固定化：去掉插件自写直发，改为回复提示词注入「已到账」

- **问题根因**：`record_money_gift`（`chat.receive.after_process`）把钱加进 `needs.money` 后，还会自己再跑一次 `_llm_generate`（prompt 写死了「开心地」「零花钱」），拿到一句话后 `ctx.send.text` 直接发给用户。这条插件直发与宿主针对用户转账消息正常跑出的 planner/replyer 回复并行双轨生成，导致一笔转账后同时出现「谢啦，正好够买奶茶」和傲娇吐槽两批口径冲突的回复。
- **改法**：
  - 删除收钱后的 LLM 代写与 `ctx.send.text` 直发块；`record_money_gift` 只负责识别金额、去重、入账、`append_event_log` 和 `_save()`，不再发话、不再单独触发 LLM。
  - `sim/money_flow.py` 的 `apply_gift` 新增关键字参数 `stream_id: str = ""`（默认兼容旧调用），在 `state.evolution["money_flow"]["gift_notices"]` 记一条 `{amount, ts, stream, used: false}`（保留 1 小时内最近 20 条）；新增纯函数 `gift_notice_text(state, now_ts, stream_id)` 与 `mark_gift_notices_used(state, now_ts, stream_id)`。
  - `inject_replyer_trend`（`maisaka.replyer.before_request`）在过掉 `world`/`stream_id`/目标私聊范围校验后，读取最近 **180 秒**内未消费、属于当前会话（或来源会话为空）的到账记录，拼一条纯事实括号注 `（已到账：支付宝收款 30 元，现有余额为 70 元）`（金额与当前钱包真实余额用 `%g` 格式化，不加任何「开心地」「自然回应」之类的情绪或行为指令）；多笔连转合并为 `（已到账：支付宝收款共 80 元（2 笔），现有余额为 180 元）`。该提示**不受 `voice.inject_hints=false`、普通 replyer 10 分钟趋势节流或睡觉状态普通趋势早退影响**，也不调用 `_hint_throttled` 消耗普通趋势节流额度；只有成功写进 `extra_prompt` 才销账（`used=True`）并 `_save()`，防止同一笔钱在后续闲聊里反复念叨。prompt 只陈述已到账事实与当前余额，不规定开心/道谢等固定情绪。

### 测试与文档

- 新增 `tests/test_greeting.py`（11 项）：覆盖真实起床时间解析与回退、早晚窗口边界、跨零点 `awake_until` 与账本归晚去重、`gate(ignore_hours=True)` 只放钟点不放硬门槛、问候 prompt/2–45 字校验/短兜底、`adaptive_rhythm` 高阻值下仍递 planner（`intent="greeting"`）、自定义 `end_hour` 下晚安触发与睡觉/开关拦截、planner 关时 LLM 直发与 LLM 关时短词直发及额度记账，以及 review 回归三项（真实 `Engine._bounds` 跨零点全尾段逐分钟放行、插件跨零点用昨夜 `bedtime` 拼窗、直发异常不烧账本但模型 `send=false` 记帐）。
- 新增 `tests/test_stuff.py`（31 项）：覆盖零食 key 合法性及与本机身体 `FOODS` `selectable` 对账、800 拆 600+200 幂等与 30 天划拨封顶守恒、`safe`/`tight`/`danger` 报价与 `danger` 绝不扣钱、收纳地判据（`is_home_location` 纯函数与新增 `desk_place_kind` 对大学各难度/中学住宿困难档/中学走读的分流）与趋势不泄露、插件级教室/食堂/路上/教学楼等非收纳地满概率连跑零库存/零桌面/零礼物拆包变化（大学生放假在家也不隔空翻宿舍抽屉）、非收纳地 `_maybe_speak` 过滤 `stuff` 与在收纳地递 planner 后销账不重复、身体收投喂成功才扣库存、拒收不动账并冷却 2 小时、离线降级、每日限额与 2 小时间隔、送礼正负匹配与否定反问不误绑、承诺到货不花她的钱且标来源（含宿舍拆你送的礼物上桌）、桌面满员优先换旧保你送的、收你买的零食拆开吃标明来源并通过 `share.accept`、趋势 `stuff_note` 可选兼容、过期清理回书桌旁才报、私聊承诺钩子过滤群聊；4 项大学宿舍专项（`desk_place_kind` 三学段/难度分流、真实 `_home_status` 对宿舍 free/rest/sleep 与教室/食堂/家/图书馆/校外判定及走读身份切换、宿舍场景文案与 `summary_text` 只写「在宿舍/宿舍桌下零食柜」不写「在家/家里」、插件在宿舍 `_maybe_stuff` 拆你送的摆件标 `user_gift` 且文案场景为宿舍）；5 项 review 回归（老存档 `day_no=30` 首拍不双拆、真实 `SimWorld` 32 天循环里零花钱只在 1800 到账那一拍按增量搬进并封顶守恒、`talk` 2h/6h 分级过期与 `mark_talked` 即时生效、模型判 `send=false` 时 `stuff` 冲动销账不重试、承诺钩子空 `sender_id`/非目标 QQ/非 private `chat_type`/过去式严格拒绝后合法私聊正常入库）。
- 扩充 `tests/test_money_and_meal_fix.py`（新增 3 项）：收钱入账全程不调 LLM、不 `ctx.send.text` 直发但钱真实入账并挂到账通知；被 10 分钟趋势节流或关闭 `inject_hints` 时 `inject_replyer_trend` 仍把「已到账」拼进 `extra_prompt` 且仅注入一次；多笔合并金额文案、超 180 秒窗口自动失效与跨会话隔离。
- **实测验证**：全量 **1047 项测试通过，0 failed**（Anaconda Python 实测退出码 0）；`tools/verify-plugin.ps1 -PluginDir plugin/maibot-mai-student` ALL GREEN（`IMPORT_OK`、`CONFIG_OK`、manifest `version=1.5.0`）。宿舍归属版另跑真实 `Engine` 大学 14 天模拟（4032 个 5 分钟采样点，覆盖宿舍、教室、图书馆、教学楼、食堂、操场、活动室、校外、校外小店、家）：非宿舍位置发生吃零食或加摆件 **0 次**；在宿舍正常吃零食、补货与添置小摆件，你答应买的礼物在回宿舍后拆开上桌并标 `user_gift`、不扣她的钱，生成的分享事实均为「在宿舍…」「宿舍桌下零食柜…」。
- `README.md` 更新 `[voice]`、`[stuff]` 配置表并补「早晚安问候」「小书桌、零食抽屉和零花钱」小节（写明大学/住校生放宿舍上床下桌、走读生放家里书桌与各自在场条件），理顺吃饭钱包与自由零花钱的用词区别，顺手修正 `config_version` 两处 `1.3.0` 旧字样残留与早晚安 `intent` 描述；版本号、`CONFIG_VERSION` 与 `test_activity_rhythm.py` 中的基线断言统一升至 `"1.5.0"`。


## v1.4.0（2026-12-27）

> 本版是 GitHub 已发布正式版 **v1.2.0 → v1.3.0** 线上的下一个版本，v1.4.0 为进行中的版本号，条目随改动续写。版本号与 `CONFIG_VERSION` 统一为 **1.4.0**，存档 `schema_version` 仍为 `1`。**配置零新增、零删除、零改名**：`[wake]`、`[voice]` 等全部字段名与默认值原样保留，旧 config.toml 直接沿用。

### 睡觉被私聊吵醒：提示文案按睡眠分期重做

- **问题**：唤醒机制本身（唤醒窗口、睡眠分期情绪、needs 增量、`world._wake_overlay` 覆盖「此刻」视图）此前已实现，但被吵醒后递给 planner/replyer 的只有一句通用短语「时段：刚被私聊消息吵醒，暂时醒着」，句尾还跟着趋势模块统一的「顺势即可」软化尾巴——纯建议、无任何表达层约束，模型可以完全无视，实测表现就是「被吵醒和没事人一样」。且分期差异文案（`wake.as_dict` 的 `summary`）只给 WebUI 和身体 API，从未进过 LLM 提示。
- **改法（只动 `interfaces/trend.py`，约 38 行）**：`trend_texts()` 开头加唤醒窗口分支，激活时不再走通用「时段」行：
  - **planner 侧**：改为「刚才在睡觉，被消息吵醒了：{分期 summary}。这几分钟是半醒状态，不是自然醒。」+ 原有的状态/刚才事件行，header 口径不变；
  - **replyer 侧**：新增 `WAKE_REPLYER_NOTES` 按分期出四档，不再套「顺势即可」：
    | 分期 | 口径 |
    | --- | --- |
    | light | 还有点迷糊，缓一下就能正常聊，回答基本正常（影响刻意最轻） |
    | deep | 整个人发沉，句子短、慢半拍；带条件句「正事正常接，纯废话按她的脾气露起床气」 |
    | rem | 梦被打断脑子乱，说话可能颠三倒四，回过神来才正常 |
    | unknown | 还有点迷糊（兜底） |
  - 「按她的脾气」把反应力度留给人设，插件不写死台词；事实部分全部来自 `wake.as_dict` 的分期 `summary`，不编造剧情。
- **没动的**：睡眠模型、分期情绪、needs 增量、唤醒窗口、`world._wake_overlay`、`_slot_phrase`（WebUI 仍在用）、10 分钟注入节流与 `target_qq` 校验全部原样。
- **已知边界（本版明确不处理）**：① 唤醒注入仍受 `hint_interval_minutes`（默认 10 分钟）节流，睡前刚聊过天时半夜第一条可能拿不到新文案；② `target_qq` 为空时唤醒钩子依旧不触发（属部署配置问题，非代码问题）。

### 测试与自检

- `tests/test_wake.py` 3 处断言对齐新文案（改为验证「被消息吵醒」注入、睡觉时段行被覆盖、「顺势即可」不再出现）；`tests/test_trend.py` 原有 5 个用例不动全过。
- 全量 **1002 项测试通过，0 failed**（Anaconda Python 实测退出码 0，含本版新增 2 项）；`CONFIG_VERSION` 基线断言同步为 `"1.4.0"`。

### 外食推荐答复收不进来：钩子文本提取与宿主载荷不匹配

- **问题（12-26 晚服务器实测实锤）**：私聊问她晚饭吃什么，你回「叉烧饭」，答复
  从未被记录——state 里晚餐行 `decision: null`、`outcome: waited_five_minutes_self_choice`，
  18:12 问、18:14 你答、18:17:44 五分钟超时后引擎自选了另一套菜；催问又发一次，
  身体侧也吃不到你点的菜。全量日志（11-13 起）检索「外食推荐已收到」为 **0 次**，
  即此钩子六周零成功，不是偶发。
- **根因**：宿主 `chat.receive.after_process` 的载荷里 `raw_message` 是**段列表**
  （`[{"type": "text", "data": "叉烧饭"}]`，见宿主 `plugin_runtime/host/message_utils.py`），
  纯文本另放在 `processed_plain_text`；而 `sim/meal_dialogue.message_text()` 只认
  字符串形态的 `raw_message`/`text`/`content` 和顶层 `segments` 键，四个全对不上，
  永远返回空串，钩子在 `if not text: return` 静默退出。既有测试全用字符串形态构造
  消息，所以 1000 项测试没拦住。
- **改法（只动 `sim/meal_dialogue.py` 的 `message_text()`）**：优先认
  `processed_plain_text`；`raw_message` 为段列表时只收 `{"type": "text"}` 段的
  字符串 `data`（图片/表情等二进制段不混入）；字符串 `raw_message`、顶层
  `text`/`content`/`segments` 旧形态继续兼容。解析、落账、结算、补偿窗口全链路不动。
- **测试**：`tests/test_meal_dialogue.py` 新增 2 个用例——宿主真实载荷形态走完整
  钩子链路后 `decision == "叉烧饭"` 且 `outcome == user_recommendation`；
  `message_text` 对宿主段列表 / `processed_plain_text` / 旧字符串形态 / 嵌套
  `data.text` / 空输入的口径逐项锁定。原 13 个用例不动全过。

### 联动称呼对齐

- 身体侧 config 里对联动对象的称呼已改为「麦麦生活-可能是学生」；本插件同步清理
  旧 ID 残留：`interfaces/body_bridge.py` 的 `SOURCE` 与 `report_environment`
  默认值、`sim/physiology.py` 上报的 `source`、`interfaces/life_api.py` 文档注释
  里的旧 ID `maibot-student-life` 统一改为 `maibot-mai-student`。`source` 在身体侧
  只是审计记录字段（去重走 `request_id`），不影响任何链路。

## v1.3.0（2026-12-26）

插件 ID 保持 **`maibot-mai-student`**。本版是 GitHub 正式版 **v1.2.0** 之后的下一个版本，从 v1.2.0 直接升级即可。主要变化：① 零花钱能主动开口要、用户转账能真进钱包；② 外食催问改为模型现场说话、你报的菜名立即结算并让身体吃到真菜；③ 「她空闲时的小打算」卡片显示预计总段数与目标分钟、看新闻不再一拖好几天、待办去重；④ review 复核确认的 5 个意图/愿望/分享问题全修；⑤ **生活随拍重做（方案 B · planner 协同）**，不再只收到一张孤零零的裸图。版本号与 `CONFIG_VERSION` 统一为 **1.3.0**，存档 `schema_version` 仍为 `1`。**配置字段兼容**：`[voice]` 新增 4 个零花钱配置项（旧配置自动补默认值），**没有删除或改名任何旧配置字段**，`[photo]` 五个字段名和默认值原样保留（只更新配置页文案）。

### 生活随拍改走 planner（方案 B）

- **不再后台直发裸图**：废弃原先把 `stream_id` 传给绘图插件、由它生成完直接 `ctx.send.image` 丢进私聊的链路（那条链路到 v1.2.0 为止都没做文字配图协同，且默认不同步进会话历史，导致图发出去后麦麦后续对话里根本不知道发过它）。现在 `_tick_once` 不再单独跑 `_maybe_send_photo` 发图，而是把「刚碰到值得记录的一角，想拍张照给 TA 看」做成一股趋势并入 `_maybe_speak` 的冲动池（与同一条普通 `event` 冲动合并，不自我竞争），经 `ctx.maisaka.proactive.trigger`（`intent="share"`）递给 planner。
- **图和话由 planner 一起办**：趋势里带上贴合当下事件的具体画面描述，并提示 planner：想把这一幕画给 TA 看就调用麦麦绘图自带的聊天工具 `draw`（由绘图插件投递到当前会话），再自然配一句想说的话；自拍趋势在 `use_self_reference=true` 时提醒 planner 按 draw 工具参数开启自我参考（`self_reference="required"`）。
- **绝不发「嘴上说拍了照但没图」的假兜底**：photo 冲动只走 planner。planner 没接、触发返回失败、`planner_trigger=False` 或宿主没有 `proactive.trigger` 时，宁可这轮不说，也**不会**退回固定文案直发文字谎称发了照片（`voice/share.fallback` 对 `photo` 明确返回空串）。学生侧也不再拿图片字节、不新增 `send.image` 权限。
- **守同一套免打扰与门槛**：因为并入 `_maybe_speak`，随拍现在先过 `voice.proactive_enabled` 和 `share.gate`（睡觉/上课/深夜限制/每日发言额度/最短开口间隔）。修掉了旧直发「关掉主动发言总开关、深夜 23:30 照样发图」的实测漏洞（新测试锁死这两种场景 0 触发）。
- **配额、间隔与同日去重**：沿用 `photo_ledger`（`state.evolution["photo_ledger"]`）记当天已向 planner 递出的随拍趋势次数与最近画面；受 `daily_limit`（默认 2，指每天最多递出的随拍趋势次数，planner 权衡后不画也会计一次递出）和 `min_gap_minutes`（默认 90 分钟，重启后从账本恢复间隔）约束；同一天同一条原始事件不再重复递。旧版遗留的 `submission_unknown` 账本行不再触发后台 recover 协程。`interfaces/drawing_bridge.py` 已删除 `submit_photo` / `recover_photo` 直发封装（vendored `DrawingClient` 原样保留不动）。
- **画面更贴、不再乱抽硬截**：`_SCENES["hobby"]` 清掉「写作业写到一半的桌面」「游戏打到一半的屏幕」这种串池项；`build_prompt` 先按事件关键词挑具体场景（看新闻→手机新闻页、拼模型→零件剪钳、画画→画纸彩铅、补作业→台灯习题册等独立 `study` 池），`text` 用 `_excerpt` 在标点处收尾、不再硬切 24 字拼「和她刚……有关的一角」病句，也不再消费全局 `random` 状态；`use_self_reference=False` 时不会再因抽中自拍空丢一次机会。
- **探测不永久卡死、自拍参数位置准确**：`drawing_bridge.available` 探测结果只短时缓存（可用 **5 分钟**、不可用 **2 分钟**后自动重试，配置热更新立即清缓存），避免开机时绘图插件尚未就绪或后来才配好模型/联动 API 时负结果被缓存一整局；自拍趋势的 `self_reference="required"` 明确提示放进 `draw` 的 `reference_options` 参数（`draw` schema 为 `additionalProperties: False`，放顶层会被拒），需绘图插件开启自我参考后生效（未开启时 draw 自动按 `off` 处理）。

### review 复核问题修复（5 项全修）

1. **线程 ID 撞号误并**：原 `_new_thread_id` 用 `len(threads(state)) + 1` 做尾号，同一线程完成删行后尾号回退，新线程分到旧 ID，`settle` 按 ID 命中别的旧线程并覆盖它的进度/时长甚至把旧线程误标完成删掉。现改为账本里**单调递增的 `thread_seq`** 序号（存 `evolution["intent"]["thread_seq"]`，跨天跨重启不回退）并做现有 ID 查重，旧格式前缀保持兼容。500 种子 × 30 天模拟压测，新旧标题不同撞号误并 **0 次**（修复前 review 探针检出 62 次）。
2. **WebUI 跨天不刷新「今天的念头」**：原先 `ensure_wishes` 只在 `home_life.generate` 里调，早晨还没进自由时段时 WebUI 一直显示昨天的愿望（甚至昨天的「正在做」）。现在 `intent.view` 每次按当前 `day` 先跑幂等的 `ensure_wishes(state, day)`（`r` 改为可选参数），并在返回里带上 `"day"`；心情驱动的社交念头（`origin="needs"`）不再把昨天的旧行机械拖成今天的 `dragging`，而是每天按当下心情重新生成——当天心情仍低就是今天的一条正常 `todo`，心情恢复了立刻不出现。
3. **补作业（study）线程 `target_minutes=0` 导致总段数不生效**：`decide` 原先只给 hobby 写 `target_minutes`，study 暗用 240 分钟兜底却不存字段。现在新建 study 线程目标 **180–240 分钟**并在 `settle` 落账，旧 study 线程在下次 `decide` 时自动补齐；`_thread_pacing` 对历史 `target_minutes=0` 的行也给出兜底估算（study 240、hobby 360、新闻 50），WebUI 卡片立即能显示「预计共 N 段」。
4. **`_chosen` 写到全局共享 Activity 上（残留污染）**：`candidates` 原先在 `chosen` 非空时用 `object.__setattr__` 往全局冻结 `Activity` 写 `_chosen`，空的时候不清——`_interest_fit` 读取它时，下一轮无 chosen 会直接吃到上一轮残留的兴趣。现在彻底去掉对全局对象的属性写入，`chosen` 作为显式参数传进 `_interest_fit(state, activity, chosen)` 与 `_thread_title_for(..., interest=...)`，纯函数无残留。
5. **「快弄完了」60% 就喊 + 同一句反复提**：`voice/share.py` 里线程分享原先 `progress >= 0.6` 就写「快要弄完了」，`interrupted` 不看进度就写「还差一点」，且没有任何同日去重，会每分钟反复向 planner 递同一趋势、或在直发兜底时一天发好几条一字不差的句子。现在：① 「快弄完了」门槛提高到 **`progress >= 0.85`**；② 打断类只在 `progress >= 0.2` 时出现，文案改为如实说「做了几段被打断了，这会儿还没弄完」，不再随口说「还差一点」；③ 新增按 `(thread_id, 阶段桶)` 记的同日分享账（`said.thread_shares`），**趋势递给 planner 成功或直发文字发出时**才记账，同一阶段当天只提一次，次日自然恢复。

### 「她空闲时的小打算」卡片修正

- **进度显示总段数与目标分钟数**：卡片改为 `第 X 段 / 预计共 N 段 · 累计 A / 约 B 分钟 · 完成 C%`。段是「坐下来弄了一次」的次数，不是预先切死的工序，所以总段数按已投入的平均每次时长和剩余分钟估算并标「预计」，同时给出目标总分钟数。
- **看新闻不再一拖好几天**：以前 `_target_minutes` 兜底把所有未特判的爱好都估成 **360–510 分钟**，「看新闻」因此动不动要做好几段；现在「看新闻」目标总时长为 **30–50 分钟**，一次空闲基本能看完。旧存档里已经按 360–510 分钟开跑的新闻线程，下次接续时自动压回 50 分钟目标，已投入进度按比例折算并落账，再弄一次就能收尾。
- **同一未完事项不再出现两条待办**：昨天从「没做完的事」生成的待办，今天既以「接着弄」进清单、又被当昨天拖着的事项复制一份（「还没做完」+「昨天就说了，今天还是没动」两行同文案）。现在同一线程/同一文案合并为一条，备注保留「昨天就说了，今天还是没动」，勾选完成时也优先按 `thread_id` 精确勾掉对应那条。

### 零花钱：能找用户要，也能收用户的转账

- **缺钱会开口**：钱包 `needs.money` 低于阈值（默认 **120 元**）且不在外食商量期间，按原有主动发言硬门槛（总开关、每日次数、上课/睡觉免打扰、最短间隔）找用户要零花钱。说什么优先递趋势给 planner 判断，planner 没接时退回本插件 LLM 润色直发；模型也没说好就不硬发固定话术。两次开口至少隔 **20 小时**（`voice.money_ask_cooldown_hours`）。
- **给钱能入账**：新 hook `mai_student_money_gift`（私聊、目标 QQ、白名单会话校验同外食答复）。只认明确送钱句式（「给你转50」「给你转了100块」「发个红包66」「转你一百」等，支持中文数字/口语简写「一百二」和角位「块X毛」，单笔限 **1–2000 元**）；疑问句、反向借钱、改口句（「给你转50，不，是100」）、非给她的钱（手续费、抢红包、发群里红包、诉苦自己生活费）以及「一个亿/100万」玩笑截断一律不认。只有在她刚要过钱后的 **4 小时**窗口内，纯数字金额（如「50」「一百」，至少 **10 元**起；写明「5块」等单位的仍按 1–2000 收）才作数，随口回「6」「1」不会入账。同一 `message_id` 24 小时内、相同文案 10 分钟内不重复入账。
- 入账直接加到 `needs.money`（不经 `meta.money` 0.4 缩放），在 `recent` 写一条带 `meta.money_gift` 的生活事件（不带 `canteen`/`writeback`，不会被当成吃饭），并触发一句 LLM 生成的收钱回话（模型没开则安静入账）。
- 新增配置（`[voice]` 节，旧配置自动补默认）：`money_ask_enabled`（默认开）、`money_ask_threshold`（默认 120）、`money_ask_cooldown_hours`（默认 20）、`money_gift_enabled`（默认开）。

### 外食催问不再发固定语句

- 问推荐后 **120–180 秒**没回时的催单，原先直接 `send.text` 三句写死的 `NUDGE_LINES` 之一，完全绕过模型。现在优先调 LLM 按当时饥饿度和餐段现编一句口语；只有 LLM 未开启、调用失败或输出不合格时才退回原三句兜底文案。仍然只催一次，最多等 **5 分钟**（或饭段结束前 **6 分钟** 兜底提前收尾）没答复就自己选。

### 推荐菜进日程、身体吃到真菜

- **病根**：
  1. 原来只认 `_DISH_WORDS` 33 个关键词，用户直接打词表外菜名（如宫保鸡丁、螺蛳粉、奶茶）会被当没回复；
  2. 身体每 5 分钟读的 `get_life_state().current.summary` 是另抽的一道假菜，根本没读实际结算的 `meta.canteen`；
  3. 引擎 hold 在 `slot_start` 后要等 `slot_end` 才结算，身体在等回复期间就已经按假菜吃过并记下去重键，等真结算出用户推荐的菜，身体这边早就不再触发——造成漏吃。
- **菜名审核（防乱加非食物，二次 review 已加固）**：消息钩子统一走 `sim/meal_dialogue.py` 的 `parse_recommendation_smart` 一个入口（不再词表内走老路绕过审核）。先按标点拆小句剔除否定/忌口/非食物/裸疑问小句（「别吃酸菜鱼」「别点酸菜鱼」直接拒；「我不吃香菜，给我来个冒烤鸭」只留下正向小句），词表内菜与词表外菜共用同一粗筛（含非食物黑名单、候选词忌口/疑问检查、「可以吗/行吗/好吗」提议后缀剥离）；词表外再交 LLM 判食物真伪并清洗菜名，且校验 LLM 返回菜名与原候选有共同实字防串台。LLM 明确判否一律不收；LLM 不可用时的本地兜底只收 **≤12 字且带明显食物特征字** 的短句。审核通过的菜名写进 `preference`，`meals.recommend_dish` 支持词表外菜名按稳定特征价（约 14–28 元）在 `physiology._meal` 真实结算。纯规则同步函数 `parse_recommendation` / `record_answer` 原行为不变（供旧接口兼容），但 `dish_for_text` 子句否定词补齐了「别吃/别点/别要」。
- **问完立即结算**：`_service_meal_wait` 在收到推荐、委托、超时自选、问句未确认放行时统一调 `engine.queue_meal_settlement`；`core/engine.py` 在 `catch_up` 开头立即 `_settle_slot` 结掉这顿，并把 `day|slot_id` 记进 `state.evolution["early_meal_slots"]`（保留 5 天）。`_settle_slot` 入口检查该表，保证跨过原 `slot_end` 时**绝不重复结算第二顿**，不影响 `last_tick` 正常推进和 `on_writeback`。
- **身体侧读到真菜**：`interfaces/life_state.py` 新增 `_align_meal_current`：有 pending 外食商量时，当前饭段对 body 报 `kind="break"`、`summary="正在商量这一顿的安排"`（不含食物词，避免身体提前触发）；立即结算完成后报回 `kind="meal"`，summary 固定用真实 `meta.canteen` 拼（如「在校外小店吃午饭：螺蛳粉」），在该饭段剩余时间内保持不变。若结算紧贴原 `slot_end` 完成（如 12:26），跨出原饭段后还有 **15 分钟补偿窗口**（不覆盖下一顿正常 meal）继续报同一 `summary/start/end` 的 meal，避免身体 5 分钟轮询恰好落在 `slot_end` 后漏吃；窗口过后恢复正常作息摘要。没走商量的普通餐 `life_state` 逻辑完全不动。身体按原有 `student|day|start-end|summary` 去重键只会触发一次。

### 测试与自检

- 新增 `tests/test_review_fixes.py`（覆盖撞号误并、跨天愿望与 WebUI `_ui_extra` 刷新、study `target_minutes` 与旧存档估算、`_chosen` 不污染全局 Activity、85% 分享阈值与同日去重、`planner_trigger` 开/关两条路径下的不重复实测、随拍方案 B 递 planner/不发裸图与文字、planner 拒绝时不发假兜底、总开关/睡觉/日上限/最小间隔门槛、探测负结果 TTL 后自动重试、自拍 `reference_options` 提示）；`tests/test_photo_bridge.py` 按方案 B 重写；`tests/test_intent.py` 补新闻时长与折算、待办去重与总段数用例；`tests/test_webui_now.py` 补 `intentCard` 总段数/目标分钟与旧字段回退渲染用例；`tests/test_money_and_meal_fix.py` 覆盖零花钱、外食审核与结算/补偿窗口（15 项，并清理两处恒真 `or True` 断言）。
- 全量测试 **`1000 passed, 0 failed`**（Anaconda Python 下实测退出码 0，`CONFIG_VERSION` 断言同步为 `"1.3.0"`；`test_llm_usage.py` teardown 报错未再出现）。
- 静态自检 `tools/verify-plugin.ps1 -PluginDir 'plugin/maibot-mai-student'` 输出 **`ALL GREEN`**（103 个 `.py` 编译通过、12 个模块独立导入 OK、宿主 SDK 配置实例化 OK、manifest 版本 `1.3.0`）。
- **拟稿时尚未部署发版**：本段所有改动先在本地工作区验证，未同步到本机正在运行的 MaiBot 目录；真机出图与 planner 是否调 `draw` 需在部署开启 `[photo].enabled` 后实际观察。

## v1.2.0（2026-12-24）

插件 ID 保持 **`maibot-mai-student`**（跨仓库联动按这个 ID 调用，不改回旧 ID）。本版收纳「假期变成有形状的日子」P1 四项、随拍联动收尾（原键恢复 + 假期词池）和轻量假期短句池；**寒假作业状态机、休学/复学/辍学不进本版**。版本号、`CONFIG_VERSION` 统一到 **1.2.0**，存档 `schema_version` 仍为 `1`。

### 假期变成有形状的日子

- **假期三阶段**：`holiday_phase(d)` 把寒暑假拆成 `rest`（普通假期）→ `cny`（除夕到初五，仅寒假）→ `winddown`（初六到假期结束；暑假取最后 10 天）。正月初一用 2024–2037 年小数据表（`lunar_new_year`），表外年份不乱推，不为此引入农历算法依赖。普通周末和清明/国庆等法定小长假不触发三阶段。
- **春节事件链**（新文件 `sim/holiday_life.py`）：除夕前贴春联、大扫除、办年货 → 除夕年夜饭 + 19:00 起守岁 → 初一拜年领压岁钱 → 初二走亲戚/在家陪爸妈 → 初三亲戚盘问（仅初高中）→ 初五后收心。每个节点同一天只发一次，直接进事件流（不走 LLM 改写文案和金额），白天事件落在 08:00–22:00 的非零时段。
- **压岁钱进真实钱包**：拜年红包 **200–600 元、按 50 元一档**随种子与年份固定，直接加进 `needs.money` 并记进 `meta.hongbao`（不走会被 `EVENT_EFFECT_SCALE` 0.4 缩放的 `meta.money`）。大学档自动降级为「返乡/在家陪爸妈过年」，不排初三亲戚盘问，也不拿期末成绩数落人。
- **年夜饭和身体吃同一桌菜**：`meals.py` 固定 3 套年夜饭菜单（水饺、清蒸鲈鱼/鱼、排骨/牛腩、虾/鸡、青菜等），家里买单 `price=0`；`life_state` 晚餐摘要写「在家吃晚餐：年夜饭（具体菜名）」，身体按 `晚餐` 关键词正常识别，事件文案与身体读到的摘要菜名一致。平时日子照常，不误伤普通晚餐。
- **收心作息**：`core/rhythm.py` 直接读 `needs.sleep_debt`（已由身体同步，单位小时），rest 期睡到自然醒时长随睡眠债还款（时长上限 11h、起床 ceiling 最多放宽 45 分钟，仍受 11:30 硬顶），第 14 天后入睡逐步后漂（每天 +3 分钟、上限 +55 分钟）；cny 期再放宽 +10 分钟；winddown 从 `wind_start` 到开学前最后一晚线性插值往上学曲线拉回，最后期限末晚对齐上学起床基线 **06:50**。大学假期 23:30 入睡上限不破。

### 假期社交与短句池

- **假期在家社交**：假期在家妈妈权重额外 +1.1（更常在跟前），`班长` 可进假期社交池，同学/班长线下权重 ×0.60（以低频微信为主）；高中周末在家原本已通的社交保持不动。
- **在家对白不串学校段子**：`at_home` 且非妈妈的对白优先取 `home_texts`，修掉大学朋辈假期在家抽到食堂/图书馆/宿舍段子的场景错位。
- **假期句池**：`home_life.py` 新增 11 组居家假期句（贴春联/小福字只在腊月廿九到初一窗口出现，其余为烤火看剧、逛年货市场、约同学逛街吃糖葫芦、超市囤零食、跟表弟抢排骨、翻年货糖果、年后聚会等），假期在家 45% 概率抽取并避开近期重复；高中 `outdoors` 池补 3 句逛街/约同学句。全部通过 `validate_activity` 与 `SCHOOL_WORDS` 检查。

### 生活随拍收尾（联动麦麦绘图）

- **假期画面词池**：`drawing_bridge.py` 新增 `_SCENES["holiday"]`（春联福字、年夜饭清蒸鱼饺子、窗外飘雪红灯笼、砂糖橘瓜子年货袋、果盘春晚、压岁红包）；事件带显式 `meta.photo_scene`（如年夜饭 `holiday`）优先识别、不要求 `free_time`，假期自由事件按文本哈希确定性约 1/3 映射到 `holiday` 场景。
- **原键 `recover()` 恢复，绝不换键重画**：提交返回 `submission_unknown`（回执不确定）时按原 `request_id` 调 `DrawingClient.recover()`。最多尝试 **5 次**、窗口 **45 分钟**、每次间隔 **150 秒**（60 秒首查）；只有查到终态（`done`）且当天未计过才补计一次 `count`，不重复扣每日额度。同一个 `request_id` 同时只跑一个恢复任务，重载时随 `_tasks` 一起取消并落盘。
- **账本跨天保留**：跨天只清 `date/count`，不再清空 `recent`（保留隔夜未确认单，裁剪长度到 20 条），账本日期在开启随拍时始终对齐当天。

### 配置与验证

- 新增 `[photo]` 配置节（`enabled=false` 默认关、`daily_limit=2`、`min_gap_minutes=90`、`use_self_reference=true`、`selfie_chance=30`），升级旧 `config.toml` 自动补新字段，旧值不动。`max_version` 保持远端 `1.5.99`（兼容 MaiBot 1.5.x）。
- 新增 `tests/test_holiday_v120.py` 与 `tests/test_photo_bridge.py`（覆盖春节链三学段/时间窗/去重/确定性 38 天字节一致、年夜饭三处口径一致、睡眠债与收心曲线、假期社交与句池校验、原键 recover 分支与恢复次数/额度/跨天账本）。
- 全量 **968 项测试通过**（顺手修了 `test_activity_rhythm.py` 写死 `CONFIG_VERSION == "1.1.0"` 的基线漏改断言）；`tools/verify-plugin.ps1` 静态自检 **ALL GREEN**。
- **本机真机部署验证（2026-12-24 完成）**：本机运行目录已迁移为 `plugins/maibot-mai-student`（v1.2.0，`id=maibot-mai-student`），存档复制到 `data/plugins/maibot-mai-student` 后由新插件正常接续读写，旧数据目录停写、原配置项（`stage`、`target_qq` 等）完整保留；本机身体插件两处 `STUDENT_PLUGIN_ID` 同步指向 `maibot-mai-student` 后日志确认「联动已接上：引擎=student 插件=maibot-mai-student」，反向 `body_sensation` 读取也在线；`on_config_update` 配置热重载验证通过（自动重置 `_photo_probe_done` 探测缓存）。
- **随拍真机边界（待配绘图平台后验出图）**：本机 `maimai-drawpic-plugin`（2.58.0）联动开关 `integration_api_enabled=true` 且 `drawpic_models` RPC 可达，但 `platforms.json` 中 `providers=[]`（未添加任何绘图平台/密钥），故 `available()` 正确返回 False，插件日志「绘图插件不可用或联动开关未开，生活随拍停用」安全降级、不影响生活推进；验证后 `[photo]` 已恢复默认（`enabled=false`、`selfie_chance=30`、`min_gap_minutes=90`）。在绘图插件里配好绘图平台后，在配置页打开 `[photo].enabled` 即可继续真机出图与 `recover()` 实收验证。文字+配图走 planner 协同仍未做。

## v1.1.1（2026-12-21）

- 兼容新版maibot 1.5.0

## v1.1.0（2026-12-18）

### 活人感与生活细节：晨间、外食、用量账本

- 初中、高中、大学的晨间统一从约 06:50 的起床点开始，按世界种子和日期在前后 5 分钟内浮动；同一个种子、同一天重算结果稳定。洗漱只留 5–9 分钟：时间够就在家坐下吃 15 分钟早饭，稍迟就在楼下早餐店买煎饼果子、手抓饼、包子豆浆等，8–11 分钟边走边吃；初高中住宿困难档在校内食堂吃 15 分钟。早饭按实际场景扣款，地点、餐名和页面记录一致，短早餐不触发外出问推荐。
- **07:40 到校**，删掉原来 07:20 的「到校·交作业」和到校后重复的早操/晨跑；早读和各学段自己的课程表照常，上午唯一的大课间单独保留。三档难度均不再为凑早餐挤掉起床时间，也不再因离线跳过饭菜就直接清空疲劳和睡眠债。
- 离线跨过饭点或整夜时，补算到点的主睡眠、所有三餐和少量代表性活动；修正长睡恢复值被重复叠加的问题，让离线后的精神与真实休息相符，而不是越睡越累或没吃饭照样满血。
- 吃饭先看钱包和地点：初高中住校固定食堂，走读有预算时午晚可去校门口小店，也能带饭或在家吃；15 元档增加煎饼果子、重庆小面、馄饨、烤冷面、炒饭等，大学食堂与周边扩充现做菜色和价位，含水煮肉片、酸菜鱼、小炒及地方小吃。只吃得起便宜窗口就老实吃，价格实扣不透支；难吃仍须来自重盐、凉硬等具体制作缺陷，不是单纯不合口味。
- 外出吃饭想换口味时会主动找用户问推荐，是否开口仍服从外出计划、场景、意愿、每日额度、冷却和免打扰。真问出口后 2–3 分钟可轻催一次，5 分钟无回复自己决定；用户明确推荐的菜在预算内优先并按这顿兑现，下一顿不沿用，“随便/你定”把选择交还角色。未开口或未被确认发出的排队消息不会卡住饭点，群聊和无关对话不改菜单。
- 新增本地用量账本与同手帐风的独立「Token 用量小账本」页面：只记这个插件自己发起的模型调用，包括校园叙事、表达润色及开启外部模型补充资料时的实际请求；宿主回复器直接调用、其他插件和宿主全站合计不计。成功、失败、超时会分别记录，服务真实上报的输入、输出、缓存命中 Token 才填数字，未上报留白而不是写零；三项本地单价齐全才估算费用，不冒充供应商账单。账本只留统计元数据，不存聊天正文或密钥。
- [README](README.md) 改为面向用户的介绍：从睁眼、早饭、校门口和大学食堂，到兴趣作品、问推荐和账本口径；版本号、清单与配置结构版本统一到 **1.1.0**，旧存档结构保持兼容。

配置页选择全面中文化。清单版本与 `CONFIG_VERSION` 由 `1.0.0` 升至 `1.1.0`，存档 `schema_version` 仍为 `1`，内部 token 与存档内容不变。

### 配置值改中文，下拉框直接可选

- 宿主配置页的下拉框以字段值本身作为显示文字，此前写在 `json_schema_extra` 里的 `{value, label}` 选项表宿主并不读取，导致难度、学段、学期、放学后安排、模型任务全部退化成文本框，只能手输英文。本次照「麦麦身体」的做法，把这些字段的**取值直接改为中文**：
  - `[world].difficulty`：`简单` / `普通` / `困难`（原 `easy` / `normal` / `hard`）；
  - `[world].stage`：`自动` / `初中` / `高中` / `大学`（原 `auto` / `junior` / `senior` / `college`）；
  - `[world].term`：`上学期` / `下学期`（原 `1` / `2`）；`[world].grade` 改为 `1`–`4` 下拉；
  - `[rhythm].evening_mode`：`自动` / `上晚自习` / `放学回家`（原 `auto` / `school` / `loose`）；
  - `[llm].narrative_task` / `polish_task`：`规划器（planner）` / `工具（utils）`（原自由文本 `planner` / `utils`）。
- 旧 config.toml 里残留的英文值由各字段的 before-validator 自动归一化成对应中文，脏值回落默认档，不需要手动改写配置。
- 存档与代码内部仍用英文 token：`plugin.py` 在配置写入世界时经 `difficulty_token` / `term_token` 翻译；`core/rhythm.py` 把 `evening_mode` 中文值翻回内部 token；`LLMSection.task_for` 把中文任务名翻回宿主任务名。`core/clock.normalize_difficulty` 与 `core/stages.parse_stage` 原有中文别名直接兼容，`core/engine` 配置视图无需改动。

### 验证

- 独立自检覆盖旧英文值归一化、默认值、脏值回落与 token 翻译（宿主 python，真实 SDK）。
- 全量 953 项自动化测试通过，包含三学段三档晨间分钟与餐费、就寝/离线恢复、外食对话、真实模型用量与账本页面渲染；`test_config_exposes_enabled_switch_with_bounded_limit` 同步断言中文默认值与 token 翻译。

## v1.0.0（2026-12-18）

发布版本、插件清单版本与 `CONFIG_VERSION` 统一为 `1.0.0`。本版把「可能是学生」从高中日程引擎扩成三学段的学生生活模拟，旧高中存档与旧版接口保留。

### 学段、开局和人设

- 新增初中（初一至初三）、高中（高一至高三）、大学（大一至大四），各有日程、课程语境、校园对白、餐食与作息边界；没有学段的旧档继续按高中读取。
- 新增 `[world].stage`（`auto` / `junior` / `senior` / `college`）、`world.major`，年级支持到大四。开局可通过 `personality.get_current` 只读当前人设；`auto` 只在有明确在读线索时判断，不把愿望、过去或亲友经历误当她本人，拿不准仍从高中开始。
- 新档可从人设带入明确兴趣、姓名及进行中/搁置的手工线索；明确现读大学专业优先，否则用世界种子稳定分配，共 21 个专业方向。专业写进 `career.major`，旧档不重抽、不改写宿主自身人设。
- 学段、年级、专业为开局维度，旧档换学段需重开；重开仍归档保留旧世界。

### 日程与活动

- WebUI 今日改成完整时间线：起床到熄灯，标清几点、在哪、做什么。入账记录来自真实事件，未来只标计划，不再只显示课堂窗口或漏掉放学后。学段不同，课表、阶段、地点与晚间安排随运行时切换；名次、纪律和强制干预只在高中旧面板保留。
- 大学按专业与大学作息运行，傍晚和夜间有更多自主安排；每晚 23:30 是真实断电封顶，晚睡设定或模型回复都不能绕过。白天不套高中早晚自习、班主任监控。
- 低压档降低学业苦情、测验压力和睡债；增加损友拆台、课堂小乐子、大学朋辈互动，初中和大学不再照搬高中焦虑文案。
- **兴趣不是日程表**：拼模型回到兴趣池，新档只按人设或明确兴趣抽样；作品按实际分钟累计，模型目标 840–1110 分钟，需分多次续做，不因点了兴趣就一两段瞬完成。其他兴趣各有动作、中断、完工和学段表达；最近重复句子会避开。
- 保留兴趣演化、关系、身体联动、主动说话及旧存档；学段对白与餐后/空闲表达按角色区分。

### 吃饭与生活费

- 新增按学段和预算结算的餐食规划，仍由身体层真实扣钱、恢复饥饿并记录窗口/质量；难吃必须有具体制作缺陷，不再用个人喜好二分。
- 初高中在校吃固定食堂，钱紧选便宜窗口，走读宽裕时可在放学后校外吃；住宿规则和预算生效。
- 大学食堂拓展为多档价位、地方菜和小炒，含酸菜鱼、水煮肉片等，也能选校外或自己弄；选择不保证每次都是山珍海味，但不再只有单一难吃/好吃标签。

### 文笔、联网与文档

- 通过本机 TRAE CN 新建独立对话，实际向 **GLM-5.3-Flash** 请教校园旁白写法并继续收全回复。将可操作的四原则落进 `core/writing_craft.py`：在场镜头/行为替她说话；句长跟着动作呼吸；认真搭台让人拆台；具体小破事收尾不升华。用于叙事生成和 planner/replyer 提示；对话原件与转录取证在本次改造的研究产物中，不属于运行依赖。
- 新增 `core/persona_bridge.py`、`core/persona_start.py`，把只读人设用于开局和表达层补充；新增 `core/online_search.py`，默认走宿主 `web.search`，按学生日常、专业、大学食堂三类短查询提供可选参考，成功结果短期缓存，超时/无权限/空结果静默退回本地事实；不把资料当指令或亲历。外部兼容接口默认关闭，需自行配置，`use_installed_plugins` 仅对显式注入适配器生效。
- 新增 `[online]` 配置节，清单 capabilities 增 `personality.get_current` 与 `web.search`；保留用户已有配置项，旧配置由宿主按默认补新字段。
- 重写 [README](README.md) 为 v1.0.0 的使用、三学段、日程、餐食、人设、联网、文笔、配置、存档和安装验证说明；新增清单备份 `_manifest.json.bak-20261218`（不参与加载或同步）。

### 验证与边界

- 全量自动化测试通过，覆盖三学段运行与专业、大学断电、人设开局、联网降级、餐食预算、作品节奏、正文口吻及完整日程页面；纯引擎实跑三学段低压/常规档无异常。
- v1.0.0 仅同步到本机宿主并保留本机 `config.toml` 与运行存档，未操作任何远端或 Git 发布。宿主真实界面已验收的项目包括已登录插件的全天日程展示；三学段由测试和受控实跑验证。

## v0.7.4（2026-12-16）

- 调整 WebUI 卡片文案：标题由「她自己在过的时间」改为更自然的「她空闲时的小打算」，副标题改为「空闲时想做的事，以及最近更愿意做的事」。仅调整展示文字与代码注释，卡片的数据、布局和交互不变。
- 同步重写 README：更新「她空闲时的小打算」的读法、八类居家活动与念头结算、v0.7.2 起主动发言的确认记账与已知边界，并删除过时的默认占位、旧确认判据和不准确的已知缺口。
- 新增标题与副标题的 WebUI 回归测试；全量 548 项测试通过，插件自检 ALL GREEN。清单版本 `0.7.3 -> 0.7.4`；`CONFIG_VERSION` 保持 `0.7.0`，`schema_version` 仍为 `1`。

## v0.7.3（2026-12-16）

- 去掉每天无条件塞入的「找人说说话」「顺手把屋里收拾一下」两条占位愿望，愿望清单只保留没做完的接续、昨日真实拖着的念头，以及心情低落到 `mood <= 0.45` 时真实冒出的社交念头。心情恢复后，当天未完成的社交念头会撤下，也不再触发主动社交冲动。
- 打通主动社交愿望的确认回写：主动发言确认成功后，对应仍为未完成或拖着的社交愿望会标成完成并记下「说过了」。planner 确认与旧直发兜底共用同一记账入口；只生成回复不算完成，普通回复或别的会话不会改动愿望。真实选择社交活动也会把已有社交愿望（包括昨天拖到今天的）勾掉。
- 兼容旧存档：没有 `origin` 的旧版社交/家务占位在读取时会被过滤，不显示、不参与主动冲动；下一次生成愿望时会把清理后的清单写回，不会把旧占位误当真实念头。
- WebUI「她自己在过的时间」没有正在接续的事时改显示「暂时没有正在接着做的事。」，与下方愿望清单区分；存在真实愿望时清单照常显示。
- 新增/更新意图、主动发言与 WebUI 回归测试；全量 547 项测试通过，插件自检 ALL GREEN（compiled 61 files、IMPORT_OK、CONFIG_OK）。清单版本 `0.7.2 -> 0.7.3`；无配置字段、默认值或存档结构变化，`CONFIG_VERSION` 保持 `0.7.0`，`schema_version` 仍为 `1`。

## v0.7.2（2026-12-16）

- 修复主动发言已发出却不计入次数的问题：不再用“回复里是否复述事实前 12 个字”判断，planner 改写后的回复也能确认。触发时记录宿主返回的流与任务号；replyer 准备阶段给本轮工具参数挂私有任务标记（关闭或节流现状注入时也保留）；回复生成后只暂存，进入发送阶段才调用 `_note_said` 记一次并落盘。
- 普通回复、别的会话、空回复、重复回调与超时任务不计入；`proactive.trigger` 返回 `success=false` 或 `queued=false` 时退回旧直发路径，避免既不进 planner 也不记账。额度、每日上限和冷却现在能读到主动发言后的真实次数。
- 修复 WebUI「她自己在过的时间」卡片的偏好行显示 `hobby / study / outdoors` 等内部英文键：改为与后端一致的中文活动名；未知键显示「其他活动」，偏好为空时仍隐藏整行。
- 新增/更新主动发言回调协议与前端渲染回归测试，全量 540 项测试通过。清单版本 `0.7.1 -> 0.7.2`；无配置字段、默认值或存档结构变化，`CONFIG_VERSION` 保持 `0.7.0`，`schema_version` 仍为 `1`。

## v0.7.1（2026-12-16）

- 修复 WebUI「此刻」卡片在非课堂时段仍显示课堂专注状态的问题：睡眠、放学、课间、休息、就餐、自习及未知时段不再显示「还听得进去／有点走神／不太在状态」；这三档短语只描述正课，仅在 `now.kind === "class"` 时显示。
- 正课原有的两档阈值 `0.55 / 0.38` 不变；卡片上的「专注 N」读数、其他时段标签以及底层 `needs.focus`、疲劳、睡眠债与课堂犯困机制均不改动，本次只调整状态文字的展示时机。
- 新增 `tests/test_webui_now.py` 20 项：直接执行页面真实的 `nowCard` 渲染，覆盖三档正课边界、各非课堂时段、专注读数保留与快照不被改写，并用真实引擎快照核对 00:57 睡眠、上午上课、午餐、17:20 放学与晚间自习。全量 523 项测试通过，插件加载自检四项通过。
- 清单版本 `0.7.0 -> 0.7.1`；无配置字段、默认值或存档结构变化，`CONFIG_VERSION` 保持 `0.7.0`，`schema_version` 仍为 `1`。
- 服务器此前为 `v0.6.0`，本次发布直接升至 `v0.7.1`，同时获得上面的界面修复与 `v0.7.0` 的分时活跃度调度、额度记账修正；服务器原有 `config.toml`、存档与活跃度历史保留。


## v0.7.0（2026-12-16）

- 修复主动发言额度上午快速耗尽：旧逻辑只要过了硬门就在每个可用 tick 递趋势并预扣额度，45 分钟间隔下约一上午可用完。新增 `voice.adaptive_rhythm`（默认开启），保留每日额度、课堂免打扰和间隔，在硬门之后按时段与剩余额度抽样，让上课低频、课间/饭点/放学后更活跃；关闭后恢复全时段同样的尝试门槛。
- 新增 `voice/activity.py` 与目标真实私聊观察器：只累计日期/小时/条数，不存正文；滚动 28 天，工作日与周末分别学习，按课表先验做 10 条平滑，支持分钟/秒级推进间隔换算、跨日重置及失败降级。运行时只写 `state.evolution.activity_rhythm`，不改存档结构。
- 修正额度记账：递交给 planner 不再预扣；仅在回复真正确认趋势被说出时计一次并清待确认；失败、无回复或未被采用不计入额度，失败尝试同样遵守冷却。
- 配置版本与清单版本同步到 `0.7.0`，新增开关默认 `true`；已有 `config.toml` 由宿主按配置版本迁移并保留其余设置。新增 `tests/test_activity_rhythm.py` 19 项；全量 503 项测试通过，宿主 SDK 静态自检四项通过。
## v0.6.0（2026-12-15）

- 定向抽取《中国式家长》Build 26214115 中与校园生活相关的静态语料：40 条校园日记、25 条学习吐槽金句、18 种人格特质、5 种父母路线及其分类台词、6 项居家运动描述；其余游戏资产未搬运。数据模块 `sim/game_flavor_data.py`，消费层 `sim/game_flavor.py`。
- 父母路线：按世界种子固定一种画风（分数至上 / 父业子承 / 中式经典 / 忽视放养 / 逗比戏精），在家跟妈妈聊成绩、借钱、闲聊时会按路线抽一句台词，并记入 `state.evolution['family']`；关系页显示「家里的画风」。
- 人格特质：每个 NPC 按世界种子 + id 固定一条特质，影响正/负面互动权重；关系列表与关系页直接显示特质，快照与事件 meta 均带 `trait`。
- 自由时间：家用运动句子并入 `sim/home_life.py` 的句子池；每天第一次自由时间解锁一条校园日记（按活动标签优先匹配，40 条轮完从头再来），同时按日期固定一句学习金句；记录落在 `state.evolution['game_flavor']`，只加字段不改 `schema_version`。
- WebUI：今日页与回忆页新增「校园手记」卡片（最新日记、已解锁进度、今日金句），关系行显示特质，关系页新增「家里的画风」。`ui` 快照新增只读键 `notebook` 与 `family`。
- 新增 `tests/test_game_flavor.py`；全量 484 项测试通过。无配置项与配置结构变更，`CONFIG_VERSION` 保持 `0.5.0`。

## v0.5.0（2026-12-15）

- 睡着时收到目标 QQ 私聊会进入短时「被吵醒」窗口：Planner、Replyer 与 WebUI 此刻卡片不再显示「在睡觉」，窗口默认保持 10 分钟（`wake.hold_minutes`，1~120），后续私聊消息自动续期，到期恢复原作息。
- 新增 `[wake]` 配置节（`enabled` 默认开启、`hold_minutes` 默认 10），配置版本 `0.4.1 -> 0.5.0`，清单版本同步到 `0.5.0`。
- 被吵醒时读取麦麦身体的睡眠分期（浅睡 / 深睡 / REM）：不同分期给学生状态带来不同的情绪、压力、疲劳与专注变化，并通过 `apply_emotion` 写回身体；同时调用身体的 `wake_by_message` 立即唤醒。身体不在线或读取失败时按未知分期轻微唤醒，不影响正常回复。
- 新增 `chat.receive.after_process` 观察钩子，只对配置的 `voice.target_qq` 私聊生效；群聊、其他私聊、配置为空或 `wake.enabled` 关闭时保持原有作息判断。
- `get_life_state` 在唤醒窗口返回 `sleep_phase="woken"` 与 `current.kind="rest"`，窗口结束恢复原值；新增回归测试覆盖唤醒、三种睡眠分期、过滤规则、窗口续期/恢复与身体不可用降级。

## v0.4.1（2026-12-15）

- 主动投递目标字段 `voice.notice_stream_id` 改为 `voice.target_qq`：只填 QQ 号（多个用逗号分隔），插件通过宿主 `chat.get_stream_by_user_id` / `chat.get_private_streams` 解析成私聊 `stream_id`，不再把配置值直接当聊天流 ID 发送。
- 清单补充 `chat.get_stream_by_user_id`、`chat.get_private_streams` 能力；配置版本 `0.4.0 -> 0.4.1`。
 - 修复 Planner / Replyer 现状注入 Hook 的返回格式：按宿主契约返回 `{"action": "continue", "modified_kwargs": ...}`，此前直接回传裸 kwargs 导致 `modified_kwargs` 被丢弃、注入不生效。
 - 修复 `_hint_streams` 实例缓存属性遮蔽同名方法导致 Hook 静默抛出 `TypeError` 的问题；缓存属性改名为 `_hint_streams_cache`。
 - Planner 与 Replyer 的现状注入节流改为互相独立，避免先执行的 Hook 把后一个节流掉。

## 2026-12-14 · 插件 ID 迁移（版本仍为 v0.4.0）

> 插件 ID 由 `shuangziG.mai-student` 改为 **`maibot-student-life`**，工作区目录同步为 `plugin/maibot-student-life/`。
> 显示名「麦麦生活-可能是学生」与版本号 0.4.0 不变。

- 宿主侧数据目录随之从 `data/plugins/shuangziG.mai-student/` 迁到 `data/plugins/maibot-student-life/`（整目录搬迁，存档与事件日志原样保留）。
- `plugins/<旧 ID>/config.toml` 随插件目录改名保留为新 ID 的配置，不重新生成。
- 联动常量同步：`interfaces/body_bridge.py` 的 `SOURCE`、`sim/physiology.py` 上报的 `source`、身体插件 `link.py` 的 `STUDENT_PLUGIN_ID` 与 `plugin.py` 的 `_STUDENT_PLUGIN_ID` 全部改为新 ID；旧 ID 调用会失败，两侧必须同时更新（本次已同时更新并部署）。
- 工具与文档里的路径一并更新：`tools/deploy-mai-student.ps1`、`tools/verify-plugin.ps1`、`tools/engine-report.py`、`tools/smoke-mai-student.py`、`docs/design/`、`docs/handoff/`。

## v0.4.0（2026-12-12）

> 这一版返工的是「她自己在过的时间」：**自由时间从抽文案变成做决定，放学后不再必然上晚自习，开口说话有了动机。**
> 界面同时重做成手帐风（第二版概念图），按宿主的真实限制（内联样式、无外部资源、暗色主题）实现。

### 自由时间：启发式，而不是句子池

- 新增 `core/intent.py`。每个自由时段只定「下一件」，走一条漏斗：
  1. **硬闸门**：饿到 0.72 只能去找吃的；累到 0.82 / 睡债 0.78 只能歇着；压力 0.80 不许再做题。
  2. **接续**：有没做完的念头优先接上——被打断过、隔得近、进度高都会加权，所以「上次被打断没做完」是真的理由。
  3. **候选打分**：偏好（享受度的滑动平均）+ 兴趣契合 + 今天的平衡（同一类做太久扣分）+ 时段 + 精力 + 状态契合；偏好低于 0.25 的整类出局。
  4. **加权抽**（随机流仍由引擎按 种子+日期+时段 派生，确定性不变）。
  5. **硬校验** `validate_activity()`：在家不许出现学校场景，时段不合、时间不够的不许落地。
  6. **结算**：进度推进 / 被打断 / 做完；偏好滑动更新；留下「接下来想干嘛」。
- `sim/home_life.py` 保留为句子库：决定说的是「做什么」，具体那句话从库里取；线程类由 `intent.compose()` 现写。**每个自由时段至少产出一条**——「只会空闲」不是生活。
- 账落在 `state.evolution["intent"]`（纯 JSON、可重放）：念头线程、今天的念头清单、偏好、平衡账、她主动说过的话。

### 放学后：制度只管在校那一段

- `core/clock.py` 新增 `evening` 参数：走读的教学日从第七节下课（17:05）起可以换成「通勤 → 晚饭 → 自由 → 洗漱 → 自由 → 睡」，不再有晚自习与值日。之前的课表一个字不动。
- `core/rhythm.py` 新增 `default_evening()`：累、压力大、脑子不清醒、心情差就回家；**明天要考试是硬约束**，再累也留校。配置 `rhythm.evening_mode` 可钉死 `school` / `loose`，默认 `auto` 交给她自己。住宿生不受影响。
- 放学后的安排和入睡时间一样，在当天第一次结算时就落账，避免「列表时现算、结算时才存」两边对不上。

### 主动开口：有意图，也有门槛

- 新增 `voice/share.py`。冲动不再只有「事件」：自己那件事有了进展、被打断想抱怨、有个念头想问你、今天累得想说一句，都会成为开口的理由。
- 门槛是一条链，任何一环不过就沉默：时段窗口 → 她自己的状态（上课/睡着不打扰）→ 今日额度 → 冷却间隔 → 值得一说的门槛。
- 说什么由模型决定（`{"send": bool, "text": "..."}`）：它说「不值得专门发一条」就不发；模型不接、返回乱七八糟、编出学校场景或数字，一律退回一句本地兜底话。
- **投递目标没配也能说了**：留空时自动找她唯一的私聊流；有多条私聊流就宁可不说——不猜、更绝不往群里发（为此在清单里加了 `chat.get_all_streams` 能力）。
- 新增配置：`voice.min_gap_minutes`（默认 45）、`voice.auto_stream`（默认开）。

### 周末有人了

- `social_ok` 不再按「是不是在家的一天」一刀切。在家的日子照样有关系事件：家里人当面说，同学隔着手机说，措辞由 `relations` 按 `at_home` 分池。

### 界面：手帐风

- `webui/overview.html` 重写：方格纸、胶带贴、荧光笔、楷体标题、手绘歪边、便签。全部用 CSS 渐变与内联 SVG，不引用任何外部文件（宿主 CSP 是 `default-src 'none'`）。
- 新增「她自己在过的时间」「今天的念头」「她刚想跟你说」三块——它们读的就是上面那套念头账。
- 暗色主题换一套「夜里的手帐」配色；窄栏用容器查询塌成一栏；焦点圈用更高优先级盖回宿主注入的 `:focus{outline:none!important}`；提示条按 `--maibot-viewport-top/height` 定位（`layout=document` 下 `position:fixed` 贴的是整页而不是可见区）。

### 兼容性

- 存档 `schema_version` 仍为 1：老存档没有 `intent` 账也能读，缺了就现建。
- 配置版本 `0.3.1 -> 0.4.0`，宿主会按新默认值做骨架迁移。
- 测试 441 条（新增 34 条：硬闸门、接续、偏好与平衡、硬校验、放学后松动、周末有人、开口门槛与模型校验）。30 天冒烟确定性通过（哈希 `ab9a20355cf927fb9c86469c`）。

## v0.3.1（2026-12-12）

> 补 v0.3.0 漏掉的两处：**在家里还会说出学校的话**，以及**课表里根本没有周末**。

### 修：人在家里，嘴上还是学校

- 走读生放学后（`home_evening`）和周末，人际事件原来照样走学校那套细节池，于是出现「课间跟同学聊了两句」「下课拉着我去小卖部」「替我值了一天日」。
- 根因不在事件文案，在**渲染层**：`detect_scene` 看到「人际」就一律判成 `social_classmate`，配的池子是「下课还笔」「传纸条换座位」，跟人在哪儿无关；润色 prompt 也没写她在家，模型自己补了个「课间」。
- 现在 `core/world.py` 给不在校的事件打 `meta.home`；`sim/relations.py` 为四类学校专属互动补了在家版文案（借作业改成要照片、值日改成代说一声、借钱改成转账、聊天改成微信）；`voice/templates.py` 新增 `social_classmate_home` 场景和 `MATE_HOME` 池，替掉「下课/小卖部/传纸条/换座位」。
- 润色 prompt 会写明「发生地点：家里（她不在学校）」，并禁掉课间、教室、讲台、晚自习、上课铃、小卖部等词；模型硬写就整句退回模板（`voice/narration.py` 的 `_accept`）。
- 实测放学后那一小时抽 62 条人际事件：`meta.home` 全中，串学校词 0 条。

### 修：课表里没有周六周日

- `core/engine.py` 与 `interfaces/webui.py` 的周课表现在固定 7 行。周六、周日标 `home`（住宿档周日是 `weekend_return`，标「返校」）。
- WebUI 课表页在这两列下面加了一段「在家的作息」：把早饭、自由、午饭、自由、晚饭、洗漱、自由按时序列成小标签，并注明睡觉时间由她自己定。空白列仍然保留——那两天确实没有「第几节课」。

### 需要说清楚的短边

- **周末仍然没有关系事件**：`social_ok` 在整天在家的日子是关的，同学和家里人都不会出现。这次只保证“出现时不串味”，没解决“周末没人”。
- **住宿档周日不是 home**：白天在家、晚上返校，`plan=weekend_return`。想让它也去体制化，需要把返校日的白天段单独拆开。
- **在场标记是硬约定**：新加的事件源如果不经过 `world.on_slot`，就不会带 `meta.home`，渲染层会退回学校话术。加事件时记得走这条路。
- 测试 407 条（新增 4 条：在家文案不串校、渲染不串校、润色 prompt 与校验拦住学校词、课表含周末）。

## v0.3.0（2026-12-12）

> 这一版返工的是「时间」：**周末不再照学校作息过，几点睡由她自己决定，在家的时间开始真的产出内容，体制化日程只覆盖在校时段。**

### 这一版你能看到的变化

- **周末不是学校作息的复制品。** `clock.PLAN_WEEKEND` 原来是学校表的翻版（08:30 起、11:30 午饭、12:30 午休、17:00 晚饭、23:00 睡）。现在只锚睡眠、洗漱、三餐，其余按 60~100 分钟切成「自由」块（`core/clock.py` 的 `_home_segs`）。
- **睡觉时间可调，默认交给模型决定。** 新增 `core/rhythm.py`：每晚 20:00 后问一次「今晚几点睡」，只收 HH:MM（认「23:40」「23点30」「凌晨1点」），解析失败或调用异常就回退默认值并记账、当晚不再追问。入睡时刻存进 `state.evolution["rhythm"]`；起床不存，只由「昨晚几点睡 + 睡多久」推出来——否则会出现「改到 01:40 才睡、第二天仍按 09:09 起」这种自相矛盾的账。
- **自由时间会主动生成内容，不再只有「没什么」。** `sim/home_life.py` 重写：约 60 条在家文案，按早/午/下午/晚/深夜 × 趋势（累、饿、压力、低落、心情好、最近在迷恋什么）分池，88% 出 1 条、长时段可能 2 条；再交给新的 `voice/life_narrative.py` 改写成第一人称叙述（长度、禁词、数字必须出自事实，异常一律吞掉，不让叙事失败拖垮一整个 tick）。
- **体制化日程只覆盖在校时段。** `core/world.py` 的 `in_school` 现在按「在教学时段且不是自由时段（住宿生例外）」或「周末处于返校窗口」判定；离校之后不跑校规、不跑班级事件，关系文案里也去掉了「课间」。
- **离线补算不再丢掉当天，也不会把昨天重放一遍。** `core/engine.py` 的 `_night` 现在只补「真的还没结算」的时段：今天不算没结束的，`last_tick` 当天不算它之前已经结过的；补出来的事件时间也拨到自己那一格，不会全挤在离线那一刻。
- **跨零点的自由尾巴不再算早上。** 熬夜拖过零点时，零点到五点那截算「还没睡」（`sim/home_life.py` 的 `_period_of`），不会冒出「起来先灌了半杯水」这种一睁眼的话。

### 新增配置（面板「作息与自由时间」）

| 键 | 默认 | 说明 |
|---|---|---|
| `rhythm.llm_bedtime` | true | 让模型自己决定今晚几点睡 |
| `rhythm.decide_hour` | 20 | 几点开始问 |
| `rhythm.school_bedtime` | 23:30 | 在校夜的基线 |
| `rhythm.home_bedtime` | 00:05 | 在家夜的基线 |
| `rhythm.home_sleep_hours` | 8.5 | 在家睡多久 |
| `rhythm.home_wake_earliest` | 07:00 | 在家最早起床 |
| `rhythm.home_wake_latest` | 10:30 | 在家最晚起床 |

### 需要说清楚的短边

- **10:30 是硬封顶**：熬到四点也只能睡到十点半，避免「一觉睡掉半天」。想更晚就调 `rhythm.home_wake_latest`。
- **住宿生（困难档）入睡仍压在零点前**，把宿舍熄灯当硬约束。
- 老存档不用迁移：`rhythm` 是新增字段，读不到就按默认值重算。

## v0.2.4（2026-12-12）

> 修两个「设定层面就错了」的问题：**走读生被安排进宿舍**、**离校后还在按课表过**。
> 这两条不是显示 bug，是模型一开始就把「走读」和「住宿」混成了一件事。

### 这一版你能看到的变化

- **走读生直接回家，没有宿舍这一站。** 普通档原来是 21:40 放学 → 值日 → 「洗漱·回宿舍 → 宿舍卧谈 → 睡前」，等于把一个走读生送进了宿舍。现在 21:55 值日结束就「回家路上 → 在家·夜里 → 睡眠」，只有困难档（住宿）保留洗漱与卧谈。
- **「宿管」只在住宿档出现。** 走读生的关系名单里不再凭空多一个宿管阿姨；实测 easy/normal 名单里没有她，hard 有。
- **离校之后不再是体制化日程。** 自由时间交给新的 `sim/home_life.py`：先看趋势（累、饿、压力、心情、最近在迷恋什么），再从符合趋势的池子里随机抽一条——「趴床上刷会儿手机」「翻了翻冰箱最后下了碗面」「翻出没拼完的模型，一坐一个多小时」。不锚节次、不锚科目，也不会冒出「晚自习」这种话。
- **班级事件只在校内发生。** 之前走读生的自由时段里会冒出「拿着名单在教室检查值日」——现在这类事件被挡在离校之后。
- **新增「重新生成世界」开关**（面板右上齿轮 → 重开一局）。名单、学号、宿管有无、兴趣起点都是开局定死的，想让新规则生效只能重开；旧存档会被移进 `data/archive/`，不会丢。配置里 `world.allow_reset` 可以彻底关掉这个按钮。
- **确认方式改成页内二次点击**：宿主把页面放在 sandbox iframe 里，没开 `allow-modals` 时 `window.confirm()` 会直接返回 false，按钮就变成「点了没反应」。现在第一次点是「上膛」（文案变「确认重开？再点一次」，5 秒自动取消），第二次才真的重开——不依赖任何弹窗。

### 需要说清楚的短边

- **自由时间只给方向，不给剧本**：一小时里发生了什么不会逐条列出，多数时段就是「没什么」。这是有意的——在家的晚上本来就没那么多事。
- **`is_boarding()` 只有一处判定**（`core/clock.py`）：地点、NPC 名单、夜间时段全靠它。以后加难度档，改这一个函数就够，别在各处再写 `== EASY`。
- **老存档里已有的宿管不会自动移除**：名单按 id 保持稳定，删人会打乱关系记录。新开档才是干净名单。

## v0.2.3（2026-12-12）

> 修「明明连上了，面板却写本地影子模型」。面板读的是 `meta.body_online`，
> 而这个字段从声明那天起**没有任何一处赋值**，所以永远是 `False`。

### 这一版你能看到的变化

- **「身体桥接」这一行现在说真话**：每次 `tick` / `flush` 都把桥的真实可用性写回 `Hooks.body_online`，WebUI 的 `meta.body_online` 随之变化——连着显示「在线」，没连显示「本地影子模型」。
- **`link.json` 不再留旧错**：探测成功后清空 `last_error`，不会出现「可用=true 但错误写着未找到提供方」这种自相矛盾的记录。
- 新增一条测试锁住这个行为（桥可用 / 不可用 / 中途掉线三种情况）。

### 需要说清楚的短边

- 这条只影响**显示**：连上与否、读的是哪个接口，仍然以 `link.json` 的 `available` / `read_api` 为准。

## v0.2.2（2026-12-12）

> 本版是「让它看得清、连得上」的一版：把 WebUI 顶部那条空白错误带修掉，
> 把“此刻”从一条时间轴换成 23 段逐时段日程；人际关系按“她是女生”重做；
> 并查清了与麦麦身体联动一直显示“不在线”的两个真根因。
> 引擎侧还顺手修了两个被折线图抓出来的 bug（钱只减不增、名次永远垫底）。

### 这一版你能看到的变化

- **顶部不再有一条空横幅**：根因是 `[hidden]{display:none}` 属于浏览器默认样式，被页面自己的 `.banner{display:flex}` 覆盖，于是 `hidden=true` 时横幅仍占 47px，露出空文字 + 重试。现在加了 `[hidden]{display:none!important}` 重置，并重写错误处理：没有可显示的原因就彻底不显示，有就是「加载失败，点重试 · 具体原因」，重试只重取失败的那一路。
- **“此刻”变成逐时段日程**：07:40 早读 → 08:00 第一节语文 → 08:45 大课间·跑操（进行中·还剩 5 分钟）→ … → 21:40 值日扫除，共 23 段。每行带时间、节次、活动与状态（已完成 / 进行中 / 还剩 N 分钟 / 还没到）。
- **她是女生了**：称谓统一为“她”，叙事 prompt 明确写“女学生 / 她的…”，并禁止使用“他”。
- **关系网新增“你”**：`id=user`、名字“你”，排在关系列表第一位，亲近 0.97。她考砸了会主动和你说（同一场考试只报一次）。
- **男同学被拉开距离**：亲近上限三档——用户 0.97 / 女同学 0.95 / 男同学 0.30，抽人权重男同学只有 0.35。实测男同学最高 0.17，隔壁班那个男生 30 天漂移后也压回 0.274。
- **联动诊断文件**：`data/plugins/maibot-student-life/link.json`，里面写 `available` / `read_api` / `last_error` / 宿主插件清单。以后再遇到“日志说不在线”直接看这个文件。

### 需要说清楚的短边

- **联动需要它先就绪**：两个插件谁先加载不确定。我们若先加载，第一次探测它还没注册公开接口，必然失败；现在保留真桥并按 TTL 每轮重连，它起来之后会自动接上——但**如果宿主这次没重载插件，旧进程仍在跑旧代码**，需要在插件页点一次重载。
- **`api.list` 是独立能力**：清单里只写 `api.call` 不够，宿主会报 `E_CAPABILITY_DENIED: api.list`。已补。
- **`component.list_loaded_plugins` 返回的是纯字符串 id 列表**，不是对象；按对象解析会得到一串空字段（我们踩过）。
- **关系页分组**仍按 role 关键词分「家/老师/学校」，「用户」会落到「学校」筛选下，不影响它出现在列表里。

### 口径（写下来，免得以后各算各的）

- **名次的体力项按“相对典型体征的偏差”算，不是绝对值。** 人群样本只按能力算分，如果我们也直接扣 raw 体力，一个身体正常的普通学生会系统性垫底（实测连续 600/600）。现在系数 0.12、偏差夹在 0~0.6：睡好吃好略加分，熬夜缺觉才真的往下掉。
- **生活费是月初托底，不是累加。** 每月 1 号若余额低于 800 就补到 800；累加式会被离线补算重复刷钱。
- **`sleep_phase` 给不出就留空串**，绝不写 `awake`——那等于替身体宣布“她醒着”。

## v0.2.1（2026-12-12）

> 修联动用的补丁版：把 `api.list` 加进能力声明，并让探测在失败后不再一次性锁死。

### 这一版你能看到的变化

- **能力声明补 `api.list`**：此前宿主直接拒绝，日志里是 `E_CAPABILITY_DENIED 未获授权能力: api.list`。
- **探测失败不再换空壳**：原实现在 `on_load` 探测失败后把桥永久换成 `NullBridge`，之后对方就绪也永远接不回来。现在保留真桥，每轮按 TTL（60 秒）重试，接上后自动声明一次环境。
- **`api.list` 列不出来时退化成“真调一次”**：但必须命中该接口的特征字段才算通——宿主对不存在的 API 会回一个空壳 `{ok:true}`，不能认。
- **RPC 超时 3 秒 → 8 秒**：身体在启动或推进仿真时一次调用能拖到 5 秒以上，实测就是 `TimeoutError`。

## v0.2.0（2026-12-12）

> 本版按真实课表重做时段表，并把日程从“模板串”升级成“启发式 + 生成”两层。
> 同时加入 50 人班级社会、兴趣与偏科演化，联动升级到麦麦身体 v1.5。

### 这一版你能看到的变化

- **时段表按真实课表重做**：早读 07:40-08:00；七节正课（08:00 / 09:05 / 10:00 / 10:55 / 14:30 / 15:25 / 16:20 起，各 45 分钟）；大课间固定在第 1 节后 08:45-09:05（长跑 + 广播体操），**下午没有大课间**；午休到 14:15；晚自习 20:10-20:50 与 21:00-21:40；21:40 放学，值日扫除到 21:55。
- **周一第 7 节班会、周五第 7 节大扫除**写进课表作为“这一节的内容”，`validate_week` 硬校验落位。学科事件对这两科让位，内容由班级按岗位产出。
- **丰富模式**：引擎判定异常 / 强度 / 方向 / 在场人（`core/beats.py`），planner 写正文（`voice/narrative.py`），事实守卫拦科目、数字、人名、时段。开关 `llm.rich_mode`；`narrative_task` 默认 planner、`polish_task` 默认 utils，另有 `all_utils` 整体降级。
- **50 人班级**：学号洗牌定死；值日是「日期→学号」的纯函数（锚点 2026-01-05），离线几天回来也不串位；班委 + 九科代表 + 网管 + 搞笑担当。14 天实测 356 条事件（班会 3 / 大扫除 8 / 值日 10 / 班费 2）。
- **兴趣与偏科会演化**：120 天实测轨迹——第 24 天萌芽“琢磨难题”，第 25 天形成“偏科·数学”，第 115 天消退；第 17 天“厌学·物理”，第 103 天消退。
- **联动升级到 v1.5**：读 `body_sensation`，写 `log_meal` / `log_exercise` / `apply_emotion`，并对外发布 `get_life_state`（别名 `get_life_status`）供身体每 5 分钟拉取。

### 需要说清楚的短边

- **`body_sensation` 不含 sleep_debt**（它在 `drunk_snapshot` 里）——本版之后身体补齐了 `sleep.debt_h`，我们已能读。
- **早读/晚自习没有具体科目**：想写“早读读语文”需要给 timetable 增字段。
- **`Classmate` 的“我”用 `note="本人"` 标记**，没有独立 `is_self` 字段。

### 这一版修掉的集成 bug

1. **钩子拿不到“正在结算的那一天”**：引擎只传了 last_tick 的日期，跨天结算时查错课表，班会与大扫除永不触发。→ 把 `day` 一起传给 `on_slot`。
2. **限流扣在“没产出”的时段上**：班级事件每天 6 条额度被前 6 个内容时段白扣。→ 先产出再计数。
3. **`Beat` 对象塞进 `meta`**：`meta` 会进 `state.recent` 并被 json 持久化，存档直接崩。→ 存 `beat.to_dict()`。
4. **误解 `narrate` 返回类型**：它收 Beat 列表、返回字符串列表，不是 LifeEvent。→ 队列存 (beat, shell) 对，拿文本回填事件与回忆。
5. **通勤槽被塞叙事**：产出“一整天都在赶下一件事”这类废话。→ 加时段黑名单。
6. **标签前缀失效**：`_TAG_MUL` 整键匹配“偏科”，而演化层写的是“偏科·数学”。→ 整键 → 前缀回退。

## v0.1.0（2026-12-11）

> 首个可运行版本：三套机制落地，装进本机实例并真实加载。

### 这一版你能看到的变化

- **制度是硬约束**：学期 / 周次 / 节次 / 考勤 / 月考排名 / 约谈冷却全部可计算；月考按能力 × 疲劳 × 运气算出九科分数与年级名次。
- **生涯会留痕**：经历按重要性入库成带日期、情绪与当时睡债的回忆，日后能被主动回引，回引后降权。
- **人有立场**：同桌、班主任、家里人、隔壁班各有亲密度 / 人情债 / 记恨 / 偏爱四维，冲突分四级，能升级也能和解。
- **时间模型**：真实时间 + 离线追平三分支（≤12 小时逐格结算；>12 小时只结算睡眠与日级并补算 6 个代表时段；>7 天压缩成一条回忆）。
- **WebUI**：今日 / 课表 / 名次 / 关系 / 回忆五个标签，单文件内联，深色跟随宿主。
