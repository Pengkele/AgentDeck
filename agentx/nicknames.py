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


def nickname(task_id: str, role: str, number: int) -> tuple[str, str]:
    """Return (nickname, nameCategory) for the one-based seat in a task."""
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("请指定任务编号")
    if not isinstance(role, str) or role not in _ROLES_V1:
        raise ValueError("未知的团队角色")
    if type(number) is not int or not 1 <= number <= _PER_ROLE_V1:
        raise ValueError("成员序号应为 1–32")
    slot = (number - 1) * len(_ROLES_V1) + _ROLES_V1.index(role)
    return _deck_v1(task_id)[slot]
