# 第二轮学习覆盖检查（round2_coverage）

检查日期：2026-11-10。输入：学习阶段收到的 221 个 id（`BV1S8Jd6ZEyq` 重复一次 → 220 个不同 id：214 个视频 BV + 6 个专栏 cv）。
检查方法：对每个 id 在 `sources/` 里按前缀找笔记、在 `transcripts/` 里找原文；再读笔记的「来源 / 学习方式」段，看有没有写「没看画面」「没读到」「只看了」之类的缺口。

## 一、总表

| 状态 | 数量 | 含义 |
|---|---|---|
| ✅ 已学 | 182 | 有笔记；有字幕的有字幕全文，没字幕的已看画面 / 烧录字幕 / 简介评论，内容基本完整 |
| ✅（仅字幕） | 20 | 有笔记和 AI 字幕全文，但浏览器面板隐藏没看画面。讲解类视频不影响结论，**只是没有站位坐标** |
| 🔶 部分 | 18 | 有笔记，但正片主要内容没读到（无字幕且没看画面），或关键画面 / 分 P 只读了 1–3 帧 |
| ❌ 缺失 | **0** | 每个输入 id 都有笔记 |

- 原文（`transcripts/`）：220 个里 219 个有文件。唯一没有的是 **cv51931138**（专栏正文只有 4 张截图，内容已直接写进笔记，不需要原文文件）。
- 大约一半的 transcript（约 110 个）不是字幕，而是「无 AI 字幕」说明 + 弹幕 / 热评 / 简介 / 抽帧记录。这是视频本身没有字幕（金乌、卡比等合集一贯不解说），不算缺失。
- 无攻略内容但已记录：BV18t3p6kEMr（同人动画）、BV1aQu46REix（娱乐速通）、BV17PuK6TEBw（胡局展示）。

## 二、缺失清单

无。220 个 id 都在 `sources/` 下有至少一份笔记。

## 三、部分覆盖清单（下次浏览器空闲时补看，按价值排序）

| BV | 笔记 | 缺什么 | 原因 | 补看建议 |
|---|---|---|---|---|
| BV1nRhT6qE5D | 金乌 精一鹿开全追猎合集 | 17P 的画面全部没看，只有简介 / 分 P 标题 / 3 楼热评 | 无字幕；标签页被其他代理占满（约 50 分钟） | 优先 P15（酒神永控汉科）、P17（闹乐 88 秒）、P1、P13 |
| BV1qLhN6xECc | 金乌 精一鹿开特色队前期合集 | 画面、字幕都没有；P6 本性难移洁版站位 [待查] | 同上 | 逐 P 截战斗后段 1–2 帧 |
| BV1aVxF69ERo | owo流星owo N16 三层谒日 boss 能洁双盘（6P） | 没字幕也没画面，只有简介和 levels 推断 | 标签页满 | 6 个 boss 各截 2–3 帧，核对能洁站位 |
| BV1S8Jd6ZEyq | 金乌 N16 精一鹿开合集（80P） | 80P 都有记录，但其中 58P 每 P 只有 1–3 帧，部署顺序和开技能时机没看到；P32 只有开局、P78 只有 360p | 无字幕无解说；面板隐藏截图超时 | 只对我们常遇到的关补帧（灌水贤者、遗忘时间、枝头陷阱、三层 boss） |
| BV12h4h6iEj4 | 有节操好 DLC1 敌人有多强 | **整片内容没读到**（两次尝试） | 无字幕，数值在画面里；截图 / canvas / OCR 都被拦 | 用 BV1P7326qEBJ_画面补读 的方法（自己的标签页 seek `<video>` 逐帧），3 分钟视频约 25 帧 |
| BV1La4t6uEcs | 明光子 树海穷局运营思路（25 分钟） | 正片没看，只有评论 / 弹幕；连分队都没核实 | 无字幕；标签页满 | 至少看各层路线选择的几帧 |
| BV1eSK66XEJB | MR流星飞 术特二结局水月永控 | 水月 / 阻挡位只来自评论描述，坐标是推断 | 没看画面；字幕一半是歌词误识别 | 截水月部署那一帧 |
| BV1DtKA6GETz | 阿鱼 小知识 | 「电表倒转」两件藏品的名字没读到 | 名字只在画面里 | 截那一帧即可 |
| BV1cutT6tETW | 糖该葡萄糖 本源研修运营思路 | 「如图放置 / B4 位置」的站位图没读到 | 没看画面 | 截站位图 |
| BV1uyKp6PE2N | 某中二的鸽子 狭路相逢 2 档收益 | 「如图所示的双券」图没读到 | 没看画面 | 截图 |
| BV1ffNZ61Ey1 | 阿巴阿ba阿baa 狙医焚决速刷 N15 | 1:37 以后实战画面、简介、评论都没拿到 | 标签页满；API 被反爬 | 截阵容 / 藏品帧 |
| BV1MRKP6CErt | RRRRRROAR 三结局源私钥作弊 | 正片没看；靠弹幕 + 热评 + 游戏数据 | 无字幕；标签页满 | 短视频，整片看一遍 |
| BV1oSKc6JEhn | 增压子 跳舞到最后 犬植浆 | 同上（起跳血量看不到） | 同上 | 同上 |
| BV1fgKA69Eb2 | 乂逆时针乂 先行一步讲解 | 同上 | 同上 | 同上 |
| BV1vXNf6zEtX | RealSuperdog 先行一步两种选择 | 同上 | 同上 | 同上 |
| BV1QsKq6GEyC | 绮梦子 二三结局开启方法 | 同上（具体节点 / 选项没逐帧核对） | 同上 | 同上 |
| BV1kDNd6GEkK | EhaBSlqm 一视同仁真假熊 | 同上 | 同上 | 同上 |
| BV17PuK6TEBw | 锅擦 N15 澄闪单人 23 连打 | 画面没看；但本身是不可复现的胡局 | 无字幕；面板隐藏 | 价值低，可不补 |

另：BV1vt3M6jEqE 笔记提到同 UP 的前三层关卡打法 **BV1YFKi66E7L**（不在本轮输入里，没学），可以放进下一轮队列。

## 四、✅（仅字幕，没看画面）

讲解 / 口播类，结论来自字幕全文；需要站位时再补画面。

| BV | 笔记 |
|---|---|
| BV19xgC66Egn | `BV19xgC66Egn_w咸瑜_武者队初见三结局` |
| BV1HzbX6tEfR | `BV1HzbX6tEfR_翎樱_地质调查分队百藏运营` |
| BV17S3R6mEH4 | `BV17S3R6mEH4_冰八八冰_三结局细节教学` |
| BV1gKKm6KEzj | `BV1gKKm6KEzj_某中二的鸽子_鼠本田忌赛马` |
| BV1DPKs6MECV | `BV1DPKs6MECV_某中二的鸽子_河谷祭祈具体数值` |
| BV1cZ3J6xEsE | `BV1cZ3J6xEsE_某中二的鸽子_迷藏的负面` |
| BV1ivg468Euq | `BV1ivg468Euq_忙的焦头烂额的阿鱼_误入奇境六种可能` |
| BV16GNd6gEYn | `BV16GNd6gEYn_凌海丿丶_速通N0新机制细节` |
| BV11bNo67EN4 | `BV11bNo67EN4_谷雨天歌_基础教学与速通N15` |
| BV1gQ3x69Em4 | `BV1gQ3x69Em4_以太像素AetherPix_3分钟简单通关` |
| BV1HLuE67EqP | `BV1HLuE67EqP_认真的恶犬_公式化速刷` |
| BV17aK166Euy | `BV17aK166Euy_五十块芝士卷_龙哥重辅开局先抓酒神饼干` |
| BV1tHJi6YEvz | `BV1tHJi6YEvz_转瞬即逝Elapse_血狼文明开化优于商店队` |
| BV1LqJX64E8B | `BV1LqJX64E8B_转瞬即逝Elapse_血狼DLC鼓励追猎科技树` |
| BV1kNNM6zEtD | `BV1kNNM6zEtD_泥嚎我雪豹_重生之冰追猎是惩罚机制` |
| BV1KbNm64EJY | `BV1KbNm64EJY_泥嚎我雪豹_伊颜轩文明开化最强` |
| BV1QegV6XEZe | `BV1QegV6XEZe_博丽灵空_1小时速通一三追猎` |
| BV1LKN16eEbc | `BV1LKN16eEbc_舟游快讯_N0开荒推荐谁` |
| BV1shtW67EdU | `BV1shtW67EdU_昀屿_N0萌新开荒` |
| BV1MLtM6VE79 | `BV1MLtM6VE79_Benren_9961_远程战术职业队全局运营` |

## 五、✅ 已学（182）

| BV / cv | 笔记（sources/） | transcript |
|---|---|---|
| BV16HKn6gEN1 | `BV16HKn6gEN1_小鬼卡比_1层` 等 9 份 | 有 |
| BV1D7Nf6YE6E | `BV1D7Nf6YE6E_凉笙づ_多边贸易300物品全局运营` | 有 |
| BV1koJq6tEKC | `BV1koJq6tEKC_昀屿_洁开文明开化全追猎四结局` | 有 |
| BV1RPum67Efg | `BV1RPum67Efg_昀屿_商店队望开百藏` | 有 |
| BV1VpMB6nEp2 | `BV1VpMB6nEp2_昀屿_洁开地质队百藏全局` | 有 |
| BV1aGng6qEio | `BV1aGng6qEio_Zackrein_萧然Q文明开化教学局` | 有 |
| BV1vtNd6FE34 | `BV1vtNd6FE34_GShanmaster_全关卡事件节点收集` | 有 |
| BV1zUtq6GEn3 | `BV1zUtq6GEn3_我好长一管血条呢_结城理带飞前三层` | 有 |
| BV1vt3M6jEqE | `BV1vt3M6jEqE_有精二就能杀攻略组_望单核商店队百藏三结局` | 有 |
| BV1hAhV6qE6s | `BV1hAhV6qE6s_有精二就能杀攻略组_新手无板藤百藏` | 有 |
| BV1YRNf6MEE8 | `BV1YRNf6MEE8_有精二就能杀攻略组_望加应急助力保下限` | 有 |
| BV1XR3X6vEDJ | `BV1XR3X6vEDJ_澈澈Fault_N16精一洁哥前两层全关` | 有 |
| BV1GQK66HEaA | `BV1GQK66HEaA_猫柳KEE_N15低藏速通一结局` | 有 |
| BV1yQKr6gEEJ | `BV1yQKr6gEEJ_好开心的呢_N15新约能天使初始队一二层紧急` | 有 |
| BV1EWxd6sEVn | `BV1EWxd6sEVn_糯米没有球_N16万分局追分` | 有 |
| BV1k3W86SEo8 | `BV1k3W86SEo8_幻天冥_幻术杯天离踏足遍历机械师` | 有 |
| BV1D9Wb6wEiY | `BV1D9Wb6wEiY_幻天冥_幻术杯青云多边贸易望开四结局` | 有 |
| BV1CgW86nE7x | `BV1CgW86nE7x_幻天冥_幻术杯团结阵线塔露拉` | 有 |
| BV12mut6jE8e | `BV12mut6jE8e_一片黄金羽_全程三星队N15` | 有 |
| BV1o1nG6QEdo | `BV1o1nG6QEdo_大纯哥哥_开拓者26分速通N16四结局` | 有 |
| BV1uqKr6DE78 | `BV1uqKr6DE78_青云_YunQing_单核萌新机制入门` | 有 |
| BV1P7326qEBJ | `BV1P7326qEBJ_有节操好_N15敌方数值` 等 2 份 | 有 |
| BV1vgub6hEEN | `BV1vgub6hEEN_维云斯_N15无藏11人三结局畸症` | 有 |
| BV1cP3e6ZEh4 | `BV1cP3e6ZEh4_克头_火陈单人N15二三连打` | 有 |
| BV1azgm67Emx | `BV1azgm67Emx_克头_全程无人N15二结局` | 有 |
| BV1yEJX6zEeA | `BV1yEJX6zEeA_MR流星飞_术特初见四结局熄日` | 有 |
| BV1G9KJ68EWV | `BV1G9KJ68EWV_染雨阳_全结局前置机制与剧情` | 有 |
| BV1W7JX6gEM9 | `BV1W7JX6gEM9_染雨阳_四结局前置机制与剧情` | 有 |
| BV16QJY6LEb7 | `BV16QJY6LEb7_白樱iridescent_文明开化全追猎四结局一图流` | 有 |
| BV1tZnJ6oExW | `BV1tZnJ6oExW_清风常入梦_文明开化N16全追猎二四连打` | 有 |
| BV1wbnK6gE5A | `BV1wbnK6gE5A_明光子_文明开化全追猎讲解` | 有 |
| BV1vaJz6pE7V | `BV1vaJz6pE7V_Zackrein_萧然Q文明开化前期开局` | 有 |
| BV1xpG36gEex | `BV1xpG36gEex_我好长一管血条呢_N15精一洁单人一层紧急` | 有 |
| BV11pNo6HEfh | `BV11pNo6HEfh_金乌_N15二三结局连打` | 有 |
| BV1Y5nc65EcG | `BV1Y5nc65EcG_jr_ashleey_最低分8步500分` | 有 |
| BV1n6az6cEyo | `BV1n6az6cEyo_亚塔Altar_谬因实践者列表` | 有 |
| BV1X4KU66EW3 | `BV1X4KU66EW3_RRRRRROAR_道中不简单` | 有 |
| BV1cVge6ZExa | `BV1cVge6ZExa_柠檬味の小小猪_N15抓位重辅第一职业队` | 有 |
| BV1VnKx6jEkV | `BV1VnKx6jEkV_阿巴阿ba阿baa_最强轮椅抓位23连打` | 有 |
| BV1tYK26ZEwk | `BV1tYK26ZEwk_春风满马_望速通二三结局` | 有 |
| BV1PR3g6iEJ3 | `BV1PR3g6iEJ3_海嗣攻略组_N15一结局四人无藏` | 有 |
| BV1hzJz6mEv3 | `BV1hzJz6mEv3_Benren_9961_失恒常量初见` | 有 |
| BV11onB6gEh3 | `BV11onB6gEh3_w咸瑜_四结局初见杀` | 有 |
| BV1HWJX6KEkH | `BV1HWJX6KEkH_转瞬即逝Elapse_四结局光荣远征赤金换位` | 有 |
| BV1e6JX6sE1J | `BV1e6JX6sE1J_碧翠克斯特蕾莎_龙哥初见取景胜地` | 有 |
| BV1eQNf6gEYc | `BV1eQNf6gEYc_南城-栀北_二结局少人速通` | 有 |
| BV1Zfxb61EyV | `BV1Zfxb61EyV_夏以南极_塔露拉挂机组合` | 有 |
| BV12zx46DEgS | `BV12zx46DEgS_六个月前的风_典训诺威尔火雨` | 有 |
| BV1axap6iEU8 | `BV1axap6iEU8_沧溟北渡_分队盖棺定论` | 有 |
| BV1cogp6fEC4 | `BV1cogp6fEC4_十字路口试制型_文明开化为什么是神` | 有 |
| BV1UsKg6tERJ | `BV1UsKg6tERJ_小鬼卡比_前瞻新机制速览` | 有 |
| BV1gGYX6DEsb | `BV1gGYX6DEsb_流流vov_百藏公式化打法` | 有 |
| BV1EQJh6qEqd | `BV1EQJh6qEqd_time_x_x__四结局克纶黍永控` | 有 |
| BV172nW6QEy7 | `BV172nW6QEy7_天离beta_火陈秒杀四结局boss` | 有 |
| BV17jxb6LEzP | `BV17jxb6LEzP_楦葉_塔露拉二技能单人四结局` | 有 |
| BV1GdKk64Eo9 | `BV1GdKk64Eo9_白樱iridescent_公式化运营焚决一图流` | 有 |
| BV1B1uJ61EJs | `BV1B1uJ61EJs_重生之冰_节点收益与路线规划` | 有 |
| BV1fL8d6eEx8 | `BV1fL8d6eEx8_里雪りあ_节点与藏品池` | 有 |
| BV14j3q6jELP | `BV14j3q6jELP_里雪りあ_节点生成透视` | 有 |
| BV17GKA6WEkh | `BV17GKA6WEkh_Tasmore梦马君_全关卡阴间程度速评` | 有 |
| BV1hHJb6JEbe | `BV1hHJb6JEbe_我好长一管血条呢_四结局开启与文明开化鹿开运营` | 有 |
| BV1nknG6REsy | `BV1nknG6REsy_我好长一管血条呢_N16特色队鹿开全关卡攻略` | 有 |
| BV1L3hG6GEkA | `BV1L3hG6GEkA_金乌_黑流地脉全关卡合集` | 有 |
| BV12gnV6vEbt | `BV12gnV6vEbt_白樱iridescent_DLC1新零件排行` | 有 |
| BV1hLp16uEAX | `BV1hLp16uEAX_阿巴阿ba阿baa_DLC1新内容预告解析` | 有 |
| BV1FVJd66Ega | `BV1FVJd66Ega_血日酱-_火陈厕所流强杀熄日` | 有 |
| BV1piJ46wEAx | `BV1piJ46wEAx_转瞬即逝Elapse_血狼熄日机制全适应` | 有 |
| BV1CYtv6yEs3 | `BV1CYtv6yEs3_妹抖鸦_三结局公式化攻略` | 有 |
| BV1Fn4z6jEch | `BV1Fn4z6jEch_小昙Amtmz_异格二结局两种永控` | 有 |
| BV1dEHe6CEWg | `BV1dEHe6CEWg_柏喙攻略组_N15职业队运营` | 有 |
| BV1Z3b16YEjB | `BV1Z3b16YEjB_重生之冰_胡局种滚雪球运营` | 有 |
| BV1Fqtd6YE21 | `BV1Fqtd6YE21_重生之冰_仙术杯运营复盘` | 有 |
| BV1RaYW65EbW | `BV1RaYW65EbW_重生之冰_做减法运营复盘` | 有 |
| BV1GDgy6VEZk | `BV1GDgy6VEZk_八云月YakumoTsuki_多边贸易望开商店队` | 有 |
| BV1iy8o6eEKa | `BV1iy8o6eEKa_暴力澄闪_商店队全局运营板藤` | 有 |
| BV1nHYc6XEFF | `BV1nHYc6XEFF_awsdf9_P1_基础` 等 5 份 | 有 |
| BV1KgJ862EUj | `BV1KgJ862EUj_凉笙づ_文明开化蓝图全追猎四结局运营` | 有 |
| BV1Zx3J6jEJi | `BV1Zx3J6jEJi_我好长一管血条呢_N15抢商店活木通用打法` | 有 |
| BV1LTJB6DEDh | `BV1LTJB6DEDh_owo流星owo_紧急圆石技艺三人无藏` | 有 |
| BV128hG6FEZb | `BV128hG6FEZb_owo流星owo_ew开前中期关卡合集` | 有 |
| BV1izuV6xEGA | `BV1izuV6xEGA_岁冬折Meafu_N15远程空弦开各关打法` | 有 |
| BV1Yy3Z6mEFD | `BV1Yy3Z6mEFD_猫猫术一键安静_术特霍尔海雅开局一到三层` | 有 |
| BV1HwnU6ZEEG | `BV1HwnU6ZEEG_千早夏小池_塔露拉全图站位解析` | 有 |
| BV1gk3h6NEEG | `BV1gk3h6NEEG_谷雨天歌_开拓者二三结局连打` 等 2 份 | 有 |
| BV1iBKP6sErH | `BV1iBKP6sErH_可导函数的平均变化率_开荒避坑指南` | 有 |
| BV18gn66nEYc | `BV18gn66nEYc_有毒的粽子_安全的角落` | 有 |
| BV12kNd6SE6L | `BV12kNd6SE6L_Moveut时差_愈创之心追忆` | 有 |
| BV1W1Nd6mESG | `BV1W1Nd6mESG_雨季生源-SORS_失与得换探测先锋` | 有 |
| BV1zdKT6zE4g | `BV1zdKT6zE4g_小黑指挥官_果腹复得之轮电表倒转` | 有 |
| BV111Kr65EiN | `BV111Kr65EiN_W1nter缘_光荣远征赤金条初雪推法` | 有 |
| BV1Unhb6gEgL | `BV1Unhb6gEgL_归月云间_三个结局开启方法` | 有 |
| BV1iHNd6PEbH | `BV1iHNd6PEbH_负衡Fu_二结局解锁与打法` | 有 |
| BV1zJNZ6VEug | `BV1zJNZ6VEug_Kono星空哒_三大结局解锁与Boss一览` | 有 |
| BV1yxNR6kEQC | `BV1yxNR6kEQC_䣩白_0到15难度效果一览` | 有 |
| BV1HLKn6LE7p | `BV1HLKn6LE7p_大日升仙_分队及开启条件` | 有 |
| BV1FbKP6aEdn | `BV1FbKP6aEdn_克林霉喵_容易踩坑的机制` | 有 |
| BV19SKJ6wEhE | `BV19SKJ6wEhE_汗血舟马_选边站` | 有 |
| BV15bKn6iEC9 | `BV15bKn6iEC9_养潮湖_无主地单核` | 有 |
| BV12tNf6dEKp | `BV12tNf6dEKp_小刹刹偷糖公司_精一望无藏枝头陷阱` | 有 |
| BV1ehKn6PELU | `BV1ehKn6PELU_法术大师-海嗣_三层鸭托邦紧急开业剪彩` | 有 |
| BV14jG365ERE | `BV14jG365ERE_自诩老魔的劳模_N15开业剪彩鸭熊双收` | 有 |
| BV1KkNd6SE5c | `BV1KkNd6SE5c_四刻幺鱼_传奇团伙合伙人会议普通` | 有 |
| BV1E4KF6jE1t | `BV1E4KF6jE1t_AAA_小匡同学_进退趋同海嗣` | 有 |
| BV1iu3u67EGr | `BV1iu3u67EGr_AAA_小匡同学_鸭托邦呛一句开业剪彩` | 有 |
| BV112nu6sEZH | `BV112nu6sEZH_不想上班456_紧急贫瘠行军` | 有 |
| BV1nZxk69E5q | `BV1nZxk69E5q_其实没有任何昵称_不解之缘简单好抄` | 有 |
| BV15qJX64Eo8 | `BV15qJX64Eo8_愛理o_O_N16紧急木本玉米精一洁` | 有 |
| BV1ReJt6HEge | `BV1ReJt6HEge_Full_of-love_普通灵魂归宿无漏` | 有 |
| BV1PxW46CE2c | `BV1PxW46CE2c_陈年老桑树_第一层遗忘时间` | 有 |
| BV1z54G6vE83 | `BV1z54G6vE83_淡烟清酒往事_灌水贤者` | 有 |
| BV1Rxge6UEth | `BV1Rxge6UEth_稗田正邪_N15精一银灰开远北猎场` | 有 |
| BV15xge6SEoV | `BV15xge6SEoV_稗田正邪_N15精一银灰开紧急急不可耐` | 有 |
| BV1yfKm6fEcm | `BV1yfKm6fEcm_不如生个叉烧猫_2人删除二结局1人删除3结局` | 有 |
| BV1jqKi6jEKg | `BV1jqKi6jEKg_泥萌都是托_三结局BOSS不带干员` | 有 |
| BV1fhNu66EDp | `BV1fhNu66EDp_爆裂黎明老爹_看不懂的机制` | 有 |
| BV1FQ8M6vEcG | `BV1FQ8M6vEcG_カワカミ_零基础第1集准备工作` | 有 |
| BV12AK865E5j | `BV12AK865E5j_欣翼来了_公式化一结局` | 有 |
| BV1yahH6UE3q | `BV1yahH6UE3q_応为_四分钟速刷900分` | 有 |
| BV12zKz66Ebo | `BV12zKz66Ebo_低配挂机研讨会_一层追猎挂机刷分` | 有 |
| BV15aNZ6NE89 | `BV15aNZ6NE89_泥萌都是托_无战斗速刷与刷襁褓` | 有 |
| BV18t3p6kEMr | `BV18t3p6kEMr_苦力怕到此一游_同人动画` | 有 |
| BV1aQu46REix | `BV1aQu46REix_三角洲经济学教父_娱乐速通` | 有 |
| BV1YwKi6uEuu | `BV1YwKi6uEuu_蝶衣叶千羽_全自动刷钱999` | 有 |
| BV1Wz336vEG5 | `BV1Wz336vEG5_yikiyikiy_高级物联终端机制` | 有 |
| BV1eLnv6rELx | `BV1eLnv6rELx_芜香芋_DLC1各卷一抓与抓牌思路` | 有 |
| BV1mExD6pE6Y | `BV1mExD6pE6Y_虎杖-悠悠_DLC1六星抓位榜` | 有 |
| BV1a4xB6bEho | `BV1a4xB6bEho_虎杖-悠悠_主要分队排行` | 有 |
| BV189xD6bE2a | `BV189xD6bE2a_曜数据_各职业抓取前三` | 有 |
| BV11WnH6ZEQd | `BV11WnH6ZEQd_流_铭_狙医八枪` | 有 |
| BV1PXHK6mEWm | `BV1PXHK6mEWm_转瞬即逝Elapse_血狼DLC抓位双盘四结局` | 有 |
| BV11Xni6NEko | `BV11Xni6NEko_爆裂黎明老爹_DLC抓位推荐` | 有 |
| BV1tqgr6sEw3 | `BV1tqgr6sEw3_旭光_文明开化是不是白板分队` | 有 |
| BV1vG4666E6r | `BV1vG4666E6r_未知de旅行_团结阵线分队锐评` | 有 |
| BV14LJe6fEfb | `BV14LJe6fEfb_晚翎a_圆神紧急圆石技艺` | 有 |
| BV1RhYy6vEaX | `BV1RhYy6vEaX_虎杖-悠悠_N15各职业六星前四抓位` | 有 |
| BV1KeY466En7 | `BV1KeY466En7_特价全麦面包_仙术杯六星抓取数` | 有 |
| BV17Qgz6TEJa | `BV17Qgz6TEJa_AAA喀兰贸易银总_各职业一抓` | 有 |
| BV1hUKP6mEMc | `BV1hUKP6mEMc_无敌的粥粥大王plus_轮椅干员从夯到拉` | 有 |
| BV1RcgQ6fEAu | `BV1RcgQ6fEAu_菠萝_披萨__多边贸易均百藏` | 有 |
| BV1Aq3n6ZELY | `BV1Aq3n6ZELY_飞鸽不咕_误入奇境生成逻辑与险路尽头位置` | 有 |
| BV19XYu6eEcJ | `BV19XYu6eEcJ_斯卡蒂迪抵地_树洞颜色识别` | 有 |
| BV1gJgG65Es2 | `BV1gJgG65Es2_五十块芝士卷_三层以上商店必有典训栏` | 有 |
| BV13Zty6JEUV | `BV13Zty6JEUV_泥嚎我雪豹_三角初华吃辅助典训` | 有 |
| BV1MDbG6ZEPg | `BV1MDbG6ZEPg_驴之主_抓位排行` | 有 |
| BV1kkJh6CEQ9 | `BV1kkJh6CEQ9_泥萌都是托_四结局生吃熄日` | 有 |
| BV1iP4V6wEMS | `BV1iP4V6wEMS_煲汤不加盐_典训诺威尔塔露拉火雨永无安宁` | 有 |
| BV14z4G6EEx3 | `BV14z4G6EEx3_美味猫猫头-_塔露拉全自动无限火雨` | 有 |
| BV1KZxt6tESA | `BV1KZxt6tESA_火与魂_冻河必抓全员自动` | 有 |
| BV1uo3N6fECM | `BV1uo3N6fECM_泥萌都是托_银灰迪斯科600攻速无限2技能` | 有 |
| BV1B9Kq6pErk | `BV1B9Kq6pErk_猫猫-X_黑流银灰无限真银斩` | 有 |
| BV1W5KF6sEg9 | `BV1W5KF6sEg9_一只铁钳号_迪斯科树洞飞雷神致敬` | 有 |
| BV1JaKP6bE6e | `BV1JaKP6bE6e_泥萌都是托_严重BUG` | 有 |
| BV1uZK667ENj | `BV1uZK667ENj_欢声的肯恩_对萌新不友好` | 有 |
| BV1jXMf6nEEa | `BV1jXMf6nEEa_三角洲经济学教父_新人震撼` | 有 |
| BV1Y7xp6nEHE | `BV1Y7xp6nEHE_Lab_alpha_全自动黑流树海` | 有 |
| BV1GCxx6FE79 | `BV1GCxx6FE79_MAA-Official_MAA6.21黑流刷实托邦` | 有 |
| BV1oRKA69E1W | `BV1oRKA69E1W_云深折竹_消除实托邦理想源` | 有 |
| BV1qvKP64EVi | `BV1qvKP64EVi_是粥粥不是舟舟啊_分队推荐梗图` | 有 |
| cv51658556 | `cv51658556_爱吃奥利奥的吱吱_零件机制图表笔记` | 有 |
| BV1V8af6zE57 | `BV1V8af6zE57_金乌___最强开局鹿开` | 有 |
| BV1rTJd6yE4U | `BV1rTJd6yE4U_八云月YakumoTsuki_N16四结局逃课望开` | 有 |
| BV1Mgnm6eExG | `BV1Mgnm6eExG_血日酱-_火陈厕所强杀熄日优化版` | 有 |
| cv53742163 | `cv53742163_晓月夜727_各肉鸽结局条件图表` | 有 |
| cv53490838 | `cv53490838_逐晓_文明开化四结局运营思路` | 有 |
| BV1my3k6aExk | `BV1my3k6aExk_妹抖鸦_二结局天猫火陈星熊公式` | 有 |
| BV1xNNZ6XEtN | `BV1xNNZ6XEtN_负衡Fu_三结局解锁与打法` | 有 |
| BV1F5Kz6ZETU | `BV1F5Kz6ZETU_TheresaHN_天猫火陈公式化二结局` | 有 |
| cv53539910 | `cv53539910_不下雪呦_多边贸易DLC1运营思路` | 有 |
| BV1e8xg6XEqz | `BV1e8xg6XEqz_白哲pure_N16文明开化四结局思路` | 有 |
| BV1C4KK66EYf | `BV1C4KK66EYf_白樱iridescent_N15及开荒抓位` | 有 |
| cv51931138 | `cv51931138_狸猫溺泉_N15个人向抓位专栏` | 无 |
| BV1fXhj6fESq | `BV1fXhj6fESq_久城kazuya_兰登战术抓位浅谈` | 有 |
| cv51804141 | `cv51804141_黑白的星子_黑流树海精简攻略` | 有 |
| BV1m3gS65ES9 | `BV1m3gS65ES9_白樱iridescent_道中逃课解法合集1` | 有 |
| BV1opge6DEm7 | `BV1opge6DEm7_芜香芋_抢商店活木小技巧` | 有 |
| BV1ZhJ86wE9W | `BV1ZhJ86wE9W_AirsonVind_光荣远征四结局赤金条拉法` | 有 |
| BV1RCnJ6TECd | `BV1RCnJ6TECd_某中二的鸽子_事件池与蓝图` | 有 |
| BV1UbbC6VECS | `BV1UbbC6VECS_芜香芋_不期而遇种类与层数范围` | 有 |
| BV1V78B6gEWu | `BV1V78B6gEWu_芜香芋_提升运营上限小技巧` | 有 |
| BV13ft264EbS | `BV13ft264EbS_某中二的鸽子_背包栏位分配与多次进黄店` | 有 |
| BV1fEGc6AEaw | `BV1fEGc6AEaw_我好长一管血条呢_开拓者教学` | 有 |
| BV1nJx96nEcN | `BV1nJx96nEcN_owo流星owo_陈塔双核紧急圆石技艺` | 有 |

## 六、仍待查：下次进游戏要核实的问题

从六份 `round2_*.md` 的「仍待查」「与手册冲突」里挑出来的，都是来源互相矛盾或只有 1 个录像，需要实战截图裁定。括号里是出处。

### A. 优先（会直接改变路线 / 结局决策）
1. **0 行动力进作战节点会不会变成追猎图**（round2_关卡打法 A-9；只有淡烟清酒 BV1z54G6vE83 一个录像）。遇到行动力 0 时进普通作战，看关名。
2. **真命运所指在事件页能不能退**（round2_结局boss 冲突 7、十；round2_运营路线 冲突 7）：单沙盘「第二个选项先退出」（柏喙）vs 进去直接开 boss（BV1G9KJ68EWV、BV1iBKP6sErH）。暂定：单沙盘可退，双沙盘有行动力时别进。下次单沙盘局在事件页截图确认。
3. **鸭托邦 / 传奇团伙的锭数门槛**（round2_关卡打法 冲突 10；round2_运营路线 1.6）：鸭托邦 19 锭也出了艰难选项；传奇团伙 52 锭却没出扎穿车胎。遇到时截顶栏锭数 + 选项。
4. **熄日（结局Ⅳ）的锁定规则**（round2_结局boss 冲突 20、十；round2_机制数值 冲突 15）：陨石 / 激光是按普攻索敌还是砸最后部署的 2 名；高台按「下→右→左→上」生成、最多 5 个。打四结局时记录被锁定的是谁。
5. **熄日 N16 出怪表**和 `levels/ISW-DF_熄日.md` 不一致（左下 7 个祭祀、没有右上出怪）。实战看一次出怪口。
6. **熄日法抗 / 物抗形态哪个更好打**；**火陈在六层算物理还是法术**（round2_关卡打法 四）。
7. **卡耗子的准确计数**（结局Ⅲ 畸症）：杀到第 14 只停手（BV1CYtv6yEs3）还是第二波最后一只 / 第 15 只（冰八八冰）。打前用 `levels/ISW-DF_畸症.md` 出怪表核对，实战数一次。
8. **攻速零件 / 加工品在结局Ⅱ是否生效**（单沙盘时能不能带进去；round2_结局boss 冲突 9）。
9. **灾厄之口后高台是否必塌**：藏品说「仅首次」vs 调谐仪式选项「击坠神明后不能摧毁高台」（round2_机制数值 C、冲突）；**焚毁「文明」封锁待部署区是否就是 90 秒**。

### B. 经济 / 地图数值（截一次图就能定）
10. **应急助力花什么、刷新几次**：希望（绿三角，6★ 4、5★ 0）+ 剩余 3 次（GShan）vs 手册「锭、刷新 4 次」。
11. **前瞻性投资取钱的代价**：每次约 12 锭无代价（萧然Q）/ 每取 1 锭扣余额递增 −5→−7（大纯）/ 约 3 手续费（克头）。下次取钱前后各截一次余额。
12. **羽瞰点照亮范围**：N3 以上是否为曼哈顿 1–2（12 格）→ 1–3（24 格），手册的「4 格 → 12 格」是否只适用 N0–N2。
13. **失与得从几层开始出**（四层 vs 五层）；**树洞**在三、四层是否会出现。
14. **一层诡意行商位置**：「中间右侧」vs 手册「险路尽头附近」。
15. **N16 数值公式**：五层精英实测 ×5.6 vs 难度表推算 ×6.4。
16. **职业队解锁计数**：招进队就算，还是要编入出战（单条评论）。
17. **文明开化下一层实托邦率**：是否必须下一层有紧急节点才刷（3 票说二层约 1/3 没有）。

### C. 关卡细节（遇到时看一眼）
18. **安保措施（鼠本）路线**：6 票「上→中、中→下、下→上」vs 血条呢字幕「上-下 下-上」。
19. **丛林法则望的位置**：[4,2]/[5,2]（卡比 P59）vs [6,1]（旧笔记）。
20. **圆石技艺**：敌人总数 → 飞鼠方向表（只有转述，没核对画面）。
21. **贫瘠行军敌人数**：画面 67 vs 数据 94；**败叶据点**画面与 levels 地图不一致（可能是 DLC1 变体）。
22. **迷藏浮标盖住文明之烬的 bug** 是否已修；**机械师 S2 盾爆炸打反伤单位导致卡死**是否已修（阿鱼评论说已修；在确认前继续按硬规则避开，不要故意测）。
23. **永无安宁「贴符」术士符落地卡死**与泥萌说的贴符怪是不是同一个敌人。

### D. 手册里仍标「未定」、第二轮给了建议但需要用户 / 实战拍板的
- §7-27 / §7-29 / §7-30 一抓（火陈 vs 洁、凛御银灰）；§7-25 绿店何时清；§7-6 一层出店留钱（建议 ≥20）与吸钱；§7-4 四层不期 vs 紧急；§7-31。见 round2_抓位 三、round2_运营路线 3。
