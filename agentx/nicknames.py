"""Task-local display names. These are playful labels, not identities or endorsements."""

from functools import lru_cache
from hashlib import sha256


# Historical tasks must keep their names. Freeze this catalog, role order and
# shuffle as v1. A future catalog needs a persisted version on new tasks.
_ROLES_V1 = ("lead", "scout", "supervisor", "executor", "acceptor")
_PER_ROLE_V1 = 32
_CATALOG_V1 = (
    ("球星", tuple("""
        姚明 易建联 王治郅 郑海霞 胡卫东 朱芳雨 韩旭 刘玉栋
        乔丹 科比 詹姆斯 库里 奥尼尔 邓肯 加内特 诺维茨基
        麦迪 艾弗森 卡特 纳什 杜兰特 韦德 哈登 约基奇
        贝利 马拉多纳 梅西 齐达内 贝克汉姆 卡卡 内马尔 姆巴佩
        巴乔 马尔蒂尼 布冯 托蒂 皮尔洛 哈维 伊涅斯塔 劳尔
        亨利 鲁尼 克洛泽 罗本 范佩西 莫德里奇 哈兰德 孙兴慜
        孙雯 王霜 武磊 孙继海 范志毅 王珊珊 赵丽娜 郑智
        马龙 樊振东 许昕 王皓 刘国梁 王楚钦 马琳 孔令辉
        邓亚萍 王楠 张怡宁 丁宁 刘诗雯 陈梦 孙颖莎 王曼昱
        林丹 李宗伟 谌龙 陶菲克 张宁 谢杏芳 陈雨菲 郑思维
        费德勒 纳达尔 德约科维奇 阿加西 桑普拉斯 郑钦文 李娜 格拉芙
        郎平 朱婷 惠若琪 袁心玥 丁俊晖 奥沙利文 亨德利 希金斯
    """.split())),
    ("歌手", tuple("""
        邓丽君 罗大佑 李宗盛 蔡琴 齐豫 潘越云 苏芮 费玉清
        许冠杰 谭咏麟 张国荣 梅艳芳 陈百强 林子祥 叶倩文 黄家驹
        张学友 刘德华 郭富城 黎明 王菲 林忆莲 陈慧娴 邝美云
        陈奕迅 容祖儿 杨千嬅 郑秀文 陈慧琳 李克勤 张敬轩 梁咏琪
        周杰伦 林俊杰 孙燕姿 蔡依林 陶喆 萧敬腾 梁静茹 张惠妹
        周华健 任贤齐 张信哲 林志炫 伍佰 齐秦 赵传 熊天平
        刘若英 莫文蔚 戴佩妮 蔡健雅 徐佳莹 张韶涵 王心凌 范晓萱
        刘欢 韩红 孙楠 毛阿敏 那英 韩磊 李健 许巍
        周深 毛不易 张杰 朴树 许嵩 汪苏泷 胡彦斌 薛之谦
        张靓颖 谭维维 李宇春 邓紫棋 黄绮珊 郁可唯 刘惜君 袁娅维
        阿黛尔 碧昂丝 蕾哈娜 夏奇拉 麦当娜 布兰妮 艾薇儿 席琳·迪翁
        猫王 帕瓦罗蒂 卡雷拉斯 波切利 中岛美雪 宇多田光 滨崎步 小野丽莎
    """.split())),
    ("科学家", tuple("""
        张衡 祖冲之 郭守敬 沈括 刘徽 贾思勰 李时珍 宋应星
        钱学森 邓稼先 于敏 黄旭华 郭永怀 孙家栋 钱三强 赵九章
        袁隆平 屠呦呦 吴孟超 李四光 林巧稚 竺可桢 茅以升 南仁东
        华罗庚 陈景润 苏步青 丘成桐 陈省身 王选 吴文俊 冯康
        杨振宁 李政道 丁肇中 吴健雄 周光召 叶企孙 彭桓武 赵忠尧
        牛顿 爱因斯坦 伽利略 哥白尼 开普勒 法拉第 麦克斯韦 伏特
        普朗克 玻尔 海森堡 薛定谔 狄拉克 费曼 费米 德布罗意
        居里夫人 门捷列夫 拉瓦锡 道尔顿 阿伏伽德罗 诺贝尔 玻意耳 卡文迪许
        达尔文 孟德尔 巴斯德 弗莱明 林奈 麦克林托克 赫胥黎 巴甫洛夫
        欧几里得 阿基米德 毕达哥拉斯 高斯 欧拉 黎曼 希尔伯特 拉格朗日
        图灵 冯诺依曼 香农 霍金 哈勃 费马 莱布尼茨 笛卡尔
        拉普拉斯 傅里叶 泊松 柯西 伽罗瓦 埃米·诺特 庞加莱 哈雷
    """.split())),
)


@lru_cache(maxsize=128)
def _deck_v1(task_id: str) -> tuple[tuple[str, str], ...]:
    # A random task UUID supplies the variability. Digest order is independent
    # of Python's hash seed, random module, locale and order of API requests.
    seed = sha256(b"AgentX/nicknames/v1\0" + task_id.encode("utf-8")).digest()

    def rank(value):
        return sha256(seed + value.encode("utf-8")).digest()

    slots = len(_ROLES_V1) * _PER_ROLE_V1
    columns = []
    for category, names in sorted(_CATALOG_V1, key=lambda pair: rank(pair[0])):
        columns.append([(name, category) for name in sorted(names, key=rank)])
    # Rotate the three categories across five role slots. Every role therefore
    # gets all three categories before it gets a repeat.
    return tuple(pair for row in zip(*columns, strict=True) for pair in row)[:slots]


def legacy_nickname(task_id: str, role: str, number: int) -> tuple[str, str]:
    """Return (nickname, nameCategory) for the one-based seat in a task."""
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("请指定任务编号")
    if not isinstance(role, str) or role not in _ROLES_V1:
        raise ValueError("未知的团队角色")
    if type(number) is not int or not 1 <= number <= _PER_ROLE_V1:
        raise ValueError("成员序号应为 1–32")
    slot = (number - 1) * len(_ROLES_V1) + _ROLES_V1.index(role)
    return _deck_v1(task_id)[slot]


# v1 is used only to relabel generated handoff lines in historical records.
# Never change a user's words, task descriptions, or stored approval evidence.
_ROLES = (*_ROLES_V1, "interpreter")
_CATALOG = (
    ("球星", """
        乔丹 科比 詹姆斯 库里 奥尼尔 邓肯 加内特 诺维茨基
        麦迪 艾弗森 卡特 纳什 杜兰特 韦德 哈登 约基奇
        贝利 马拉多纳 梅西 齐达内 贝克汉姆 卡卡 内马尔 姆巴佩
        巴乔 马尔蒂尼 布冯 托蒂 亨利 鲁尼 莫德里奇 哈兰德
    """),
    ("运动员", """
        费德勒 纳达尔 德约科维奇 阿加西 桑普拉斯 大坂直美 小威 格拉芙
        博尔特 菲尔普斯 舒马赫 汉密尔顿 维斯塔潘 莱科宁 阿隆索 塞纳
        羽生结弦 拜尔斯 科马内奇 欧文斯 劳达 普罗斯特 维特尔 泰森
        阿里 伍兹 格雷茨基 贝蒙特 刘易斯 拉德克里夫 索普 德雷塞尔
    """),
    ("音乐人", """
        阿黛尔 碧昂丝 蕾哈娜 夏奇拉 麦当娜 布兰妮 艾薇儿 席琳·迪翁
        猫王 帕瓦罗蒂 卡雷拉斯 波切利 中岛美雪 宇多田光 滨崎步 小野丽莎
        斯威夫特 普林斯 鲍伊 列侬 迪伦 惠特尼 蕾妮 诺拉
        巴赫 贝多芬 莫扎特 肖邦 德彪西 舒伯特 久石让 坂本龙一
    """),
    ("乐队", """
        披头士 滚石 皇后 平克弗洛伊德 涅槃 金属乐队 林肯公园 酷玩
        绿日 电台司令 绿洲 老鹰 枪花 深紫 黑色安息日 齐柏林飞艇
        北极猴子 缪斯 共和时代 魔力红 珍珠果酱 模糊 街头霸王乐队 史密斯飞船
        红辣椒乐队 梦剧院 西城男孩 后街男孩 想象之龙 蠢朋克 化学兄弟 单向组合
    """),
    ("科学家", """
        牛顿 爱因斯坦 伽利略 哥白尼 开普勒 法拉第 麦克斯韦 伏特
        普朗克 玻尔 海森堡 薛定谔 狄拉克 费曼 费米 德布罗意
        居里夫人 门捷列夫 拉瓦锡 道尔顿 阿伏伽德罗 诺贝尔 玻意耳 卡文迪许
        达尔文 孟德尔 巴斯德 弗莱明 林奈 麦克林托克 赫胥黎 巴甫洛夫
    """),
    ("数学与计算", """
        欧几里得 阿基米德 毕达哥拉斯 高斯 欧拉 黎曼 希尔伯特 拉格朗日
        图灵 冯诺依曼 香农 霍金 哈勃 费马 莱布尼茨 笛卡尔
        拉普拉斯 傅里叶 泊松 柯西 伽罗瓦 埃米·诺特 庞加莱 哈雷
        洛夫莱斯 巴贝奇 霍珀 迪杰斯特拉 高德纳 帕斯卡 贝叶斯 维纳
    """),
    ("艺术家", """
        莫奈 梵高 达芬奇 毕加索 马蒂斯 雷诺阿 塞尚 德加
        高更 莫迪利亚尼 夏加尔 康定斯基 蒙德里安 达利 米罗 克利
        伦勃朗 维米尔 拉斐尔 米开朗基罗 罗丹 波提切利 卡拉瓦乔 丢勒
        爱德华霍普 葛饰北斋 弗里达 安迪沃霍尔 波洛克 草间弥生 康斯特布尔 特纳
    """),
    ("政要", """
        林肯 华盛顿 杰斐逊 罗斯福 肯尼迪 奥巴马 艾森豪威尔 杜鲁门
        丘吉尔 撒切尔 梅杰 布莱尔 默克尔 科尔 阿登纳 勃兰特
        戴高乐 希拉克 密特朗 马克龙 曼德拉 尼赫鲁 英迪拉 甘地
        哈维尔 戈尔巴乔夫 佩雷斯 安南 萨达特 阿塔图尔克 特鲁多 阿尔登
    """),
    ("作家", """
        莎士比亚 雨果 巴尔扎克 狄更斯 简奥斯汀 勃朗特 奥威尔 伍尔夫
        卡夫卡 海明威 福克纳 马尔克斯 博尔赫斯 泰戈尔 济慈 雪莱
        拜伦 但丁 歌德 席勒 黑塞 托尔斯泰 契诃夫 普希金
        村上春树 夏目漱石 川端康成 芥川龙之介 阿西莫夫 托尔金 凡尔纳 柯南道尔
    """),
    ("电影人", """
        卓别林 赫本 梦露 费雯丽 葛丽泰 斯特里普 温斯莱特 基顿
        斯皮尔伯格 诺兰 库布里克 斯科塞斯 科波拉 希区柯克 卡梅隆 卢卡斯
        宫崎骏 黑泽明 北野武 细田守 新海诚 小津安二郎 今敏 高畑勋
        帕西诺 德尼罗 汉克斯 皮特 基努 盖里奇 韦斯安德森 塔可夫斯基
    """),
    ("社会人物", """
        南丁格尔 海伦凯勒 马丁路德金 马拉拉 图图 珍古道尔 卡森 格蕾塔
        阿姆斯特朗 加加林 奥尔德林 柯林斯 特列什科娃 萨莉赖德 梅杰米森 哈德菲尔德
        麦哲伦 库克船长 阿蒙森 沙克尔顿 斯科特 希拉里 丹增 厄哈特
        乔布斯 盖茨 巴菲特 贝索斯 马斯克 沃兹尼亚克 伯纳斯李 托瓦兹
    """),
)
_CATALOG = tuple((category, tuple(names.split())) for category, names in _CATALOG)


@lru_cache(maxsize=128)
def _deck(task_id):
    seed = sha256(b"AgentX/nicknames/v2\0" + task_id.encode("utf-8")).digest()

    def rank(value):
        return sha256(seed + value.encode("utf-8")).digest()

    columns = [[(name, category) for name in sorted(names, key=rank)]
               for category, names in sorted(_CATALOG, key=lambda item: rank(item[0]))]
    return tuple(pair for row in zip(*columns, strict=True) for pair in row)


def _slot(task_id, role, number):
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("请指定任务编号")
    if not isinstance(role, str) or role not in _ROLES:
        raise ValueError("未知的团队角色")
    if type(number) is not int or not 1 <= number <= 32:
        raise ValueError("成员序号应为 1–32")
    return (number - 1) * len(_ROLES) + _ROLES.index(role)


def nickname(task_id, role, number):
    index = _slot(task_id, role, number)
    return _deck(task_id)[index]


def costume(task_id, role, number):
    # Low four bits: 12 original families and four animal slots. The other
    # bits control colors and symbols. Do not derive a likeness from an alias.
    index = _slot(task_id, role, number)
    key = f"AgentX/costume/v1/{task_id}/".encode()
    offset = sha256(key).digest()[0]
    variant = sha256(key + str(index).encode()).digest()[0]
    return 16 * variant + (offset + index * 5) % 16
