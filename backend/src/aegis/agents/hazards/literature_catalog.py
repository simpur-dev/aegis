"""Version-specific page locators and fingerprints. Full text stays in the local index."""

import hashlib
from typing import NamedTuple


class Document(NamedTuple):
    filename: str
    sha256: str
    title: str
    publication: str
    doi: str
    first_page: int
    extraction: str


DOCUMENTS = {
    "avalanche": Document(
        "雪崩形成机制及危险性评价方法综述.pdf",
        "e963e464eee79965cc9e89796f2b6a67ac2b96f50c926bd40a9251ee75e6d471",
        "雪崩形成机制及危险性评价方法综述",
        "沈丹祎、杨剑、朱永生、吴家耀、杨江涛 · 地球科学 · 2026 年 51 卷 4 期 · 1513–1528",
        "10.3799/dqkx.2025.277",
        1513,
        "PDF 文本层",
    ),
    "lake_outburst": Document(
        "新藏公路沿线流域冰湖变化与冰湖溃决洪水危险性评估.pdf",
        "02109b146579e9672ab1c914ff9025a9749107296f76d018197a271c5cc644ff",
        "新藏公路沿线流域冰湖变化与冰湖溃决洪水危险性评估",
        "常家豪等 · 湖泊科学 · 2025 年 37 卷 4 期 · 1457–1469",
        "10.18307/2025.0443",
        1457,
        "中文 OCR · 摘录已对照原页",
    ),
    "general": Document(
        "西藏自治区地质灾害危险性评估技术要求.doc",
        "1e443d72536952b153f4af85cfb5f3ea9801ade86ca48343ab43e29ea51227b6",
        "西藏自治区地质灾害危险性评估报告编制及审查技术要求（试行）",
        "导入的试行文本 · 仅供方法对照，未核实现行效力",
        "",
        0,
        "LibreOffice 转换 · 以原件章条为准",
    ),
}


class Passage(NamedTuple):
    document: str
    page: int
    section: str
    topic: str
    application: str
    tasks: str
    keywords: str
    anchor: str
    length: int
    digest: str
    hazard: str = ""

    def extract(self, text: str) -> str:
        start = text.find(self.anchor)
        while start >= 0:
            quote = text[start : start + self.length]
            if hashlib.sha256(quote.encode()).hexdigest() == self.digest:
                return quote
            start = text.find(self.anchor, start + 1)
        raise ValueError(f"摘录未通过原页复核 {self.document} / {self.page} / {self.topic}")


# Each normalized passage must match the reviewed text, including after OCR updates.
PASSAGES = (
    Passage(
        "avalanche",
        4,
        "1.2 雪崩类型划分",
        "雪崩分类",
        "区分雪崩类型时，同时核对地貌、物质组成与积雪状态。",
        "history",
        "类型 分类 状态",
        "雪崩类型划分",
        31,
        "40b5aee70ad955eb7e03d51bd92bba9e4692d1ce7c4324d4ab21ac9963c05708",
    ),
    Passage(
        "avalanche",
        4,
        "1.2 雪崩类型划分",
        "沟槽型雪崩",
        "复原运动路径时，分别标注积雪区、运动区和堆积区。",
        "reconstruction",
        "沟槽 路径 运动区 堆积区",
        "沟槽型雪崩则",
        45,
        "9478b4f9d8347e176f1df804d043cd08ef42c07900f4ef3b3a64c4eddf01616b",
    ),
    Passage(
        "avalanche",
        4,
        "2.1 雪崩影响因素",
        "地形因素",
        "筛选地形变量时，坡度之外还要检查坡向、曲率等信息。",
        "terrain",
        "坡向 曲率 粗糙度 森林 坡度",
        "除了坡度，坡",
        46,
        "7461e40c662c25f33b2937dc6f19c3c700d5ba704b7ffd0ff69497625f8ca60a",
    ),
    Passage(
        "avalanche",
        4,
        "2.1 雪崩影响因素",
        "形成机制",
        "判断形成条件还需要积雪和气象资料。",
        "susceptibility",
        "成因 机制 气象",
        "雪崩的形成受",
        29,
        "dbd1432688ed69d4053d24fa945e79fe3b53e15a272e396a86245984de6ca199",
    ),
    Passage(
        "avalanche",
        5,
        "2.1 雪崩影响因素",
        "新雪条件",
        "研究新雪雪崩时应区分降雪强度和密度。",
        "reconstruction",
        "降雪 密度 新雪",
        "降雪是大型灾",
        40,
        "6f32e427bfb6315a421f58774f855f34c99e01808b262e21899a2e1fe46d7173",
    ),
    Passage(
        "avalanche",
        5,
        "2.1 雪崩影响因素",
        "风运雪",
        "研究雪层稳定性时，关注风运雪和层间差异。",
        "susceptibility",
        "风运雪 风速 风力 风向",
        "风运雪使得不",
        42,
        "5a2b5883a8fa227886c74e18b301b80d6ad1b207bfa2abdf675d1945fbd324a2",
    ),
    Passage(
        "avalanche",
        8,
        "3 雪崩危险性评价",
        "评价尺度",
        "区域分析和单条路径的评价尺度不同。",
        "susceptibility",
        "稳定性 抛程 评价尺度 危险性等级",
        "雪崩危险性评",
        88,
        "92cabde69eec52255598390cf9b9867847c8cb14201a38de2228aa152c2b4080",
    ),
    Passage(
        "lake_outburst",
        4,
        "2.2.1 冰湖边界提取",
        "冰湖边界",
        "复核遥感提取的湖界时，可参照文中的人工修订步骤。",
        "history",
        "遥感 影像 边界 NDWI 目视 解译",
        "本文在采用N",
        44,
        "47520a557c2df0dc883a10eba1a4d2b5197a7d634cd0af20951a0b723378db9c",
    ),
    Passage(
        "lake_outburst",
        4,
        "2.3.1 评估指标选取",
        "坝体指标",
        "核对冰碛坝几何资料时，区分坝宽和背水坡坡度。",
        "terrain",
        "坝体 坝宽 背水坡 坡度 稳定性",
        "冰碛坝宽度和",
        23,
        "a80fa5db2b0fd61389742fe1ebde5bd4a85267d1f113086021043ef4c8d8bc9e",
    ),
    Passage(
        "lake_outburst",
        4,
        "2.3 GLOF 危险性评估",
        "研究方法",
        "对照该文的评价方法时，需另行验证本区指标和权重。",
        "susceptibility",
        "模糊 模型 评价方法 GLOF",
        "本研究采用模",
        31,
        "0513bd6a5adf9f2a9f22840881a479197e670ac507f03b80fb2ed54457fb6873",
    ),
    Passage(
        "lake_outburst",
        4,
        "2.3 GLOF 危险性评估",
        "潜在诱因",
        "复原时可按文献列出的诱因逐项查证，单凭同期降水无法归因。",
        "reconstruction",
        "地震 强降雨 融化 触发 诱因",
        "引发冰湖溃决",
        34,
        "c9d727066f31d120a0c236c760d9b9eabdf9db4bd019a51a517f1a2b4737da0f",
    ),
    Passage(
        "lake_outburst",
        4,
        "2.3.1 评估指标选取",
        "湖面与体积",
        "湖面面积可用于间接分析，报告应区分代理指标和实测体积。",
        "terrain",
        "深度 体积 面积 规模",
        "冰湖面积常用",
        33,
        "8ab5104d7f641680fb30a954c301d3b9573d24e6d0b06e5c0d5a9366e83cda06",
    ),
    Passage(
        "lake_outburst",
        4,
        "2.3.1 评估指标选取",
        "母冰川距离",
        "空间分析还需考虑冰湖与母冰川的相对位置。",
        "terrain",
        "冰舌 距离 母冰川",
        "冰湖与母冰川",
        28,
        "2946a3cb29f728b372f5c6812875cbe56178e25ef11efa6d0612af2f814c00e0",
    ),
    Passage(
        "general",
        14,
        "第二章 2.2 以往工作程度",
        "资料溯源",
        "复核历史资料时，留意采集精度和成果时间。",
        "history",
        "资料 精度 溯源 以往",
        "阐述以往工作",
        56,
        "fab0234aa0c347f51b5710f3e97ffed7bf1f2e7c6739c51857b00944286eac60",
    ),
    Passage(
        "general",
        14,
        "第二章 2.3 工作方法及完成工作量",
        "工作量记录",
        "核对研究范围与调查点数量。",
        "susceptibility",
        "工作量 调查点 仪器",
        "表格中必须体",
        21,
        "d30d47b156d1a85955d5f7d1b67b1f2e111d3bb02524347d4f0e32a184943e5e",
    ),
    Passage(
        "general",
        15,
        "第二章 2.4.1 评估范围",
        "泥石流流域",
        "中心半径检索得到的样本范围不能代替流域边界。",
        "terrain susceptibility",
        "流域 评估范围 边界",
        "发育泥石流的",
        28,
        "6be3c0afd9c010c7fddff67fb7ccbfbd16f519a5cd0ebf660e56a5741a404f13",
        "debris_flow",
    ),
    Passage(
        "general",
        21,
        "第二章 3.2 气象水文",
        "降雨资料",
        "复原时注明雨量统计范围，并核对降雨强度资料的完整性。",
        "reconstruction",
        "气象 降水 降雨 雨量",
        "内容尽可能反",
        54,
        "c1582edf8d66f4b97c7c0d07f49cf04710a51d949896eb4cb0586caa502ba071",
    ),
    Passage(
        "general",
        21,
        "第二章 3.2 气象水文",
        "水系关系",
        "区分所属水系与近邻冲沟。",
        "",
        "水系 河网 水文 冲沟",
        "明确评估区所",
        30,
        "cc956ebd4f73bf32d3b205ca1a41d12d339e0717f705733d35383930ad392635",
    ),
    Passage(
        "general",
        22,
        "第二章 3.3 地形地貌",
        "地貌尺度",
        "区域地貌和局部微地貌需要分层描述。",
        "terrain",
        "微地貌 地貌类型",
        "应先详细论述",
        44,
        "208543ae4eca7a4db5c714b1648208b54f81475054f67a90abbca9e531f7270e",
    ),
    Passage(
        "general",
        24,
        "第二章 4.1 地质灾害类型特征",
        "隐患点来源",
        "对照历史记录和调查清单时，分别标注点位来源。",
        "history",
        "在册 隐患点 调查 来源",
        "说明是历史在",
        25,
        "e51fd31ab74ffab8046d2f4ceac00407b8b39a8825d46ddc1350fbd10a734127",
    ),
    Passage(
        "general",
        25,
        "第二章 4.1 地质灾害类型特征",
        "泥石流调查要素",
        "核查历史泥石流的定位口径和物源资料。",
        "history",
        "物源 出山口 泥石流调查",
        "泥石流：地理",
        53,
        "135680cb3c133de7b9ad389f9cda4416d4e9b2460ed09d13205dc2b02e3d408f",
        "debris_flow",
    ),
    Passage(
        "general",
        24,
        "第二章 4.1 地质灾害类型特征",
        "滑坡调查要素",
        "核查滑坡中心坐标和变形记录。",
        "history",
        "不稳定斜坡 滑坡调查",
        "滑坡（不稳定",
        57,
        "db6e6c47df1359e7c9f332d10fa976f448974949a08d6fade0ff5aa728e61379",
        "landslide",
    ),
    Passage(
        "general",
        25,
        "第二章 4.1 地质灾害类型特征",
        "崩塌调查要素",
        "核查危岩位置和堆积体记录。",
        "history",
        "危岩 崩塌调查",
        "崩塌：地理位",
        68,
        "29c25e5fecc21396db2687a6dd5a87934cfe0a3006a32566db2219afc4c3eafc",
        "rockfall",
    ),
    Passage(
        "lake_outburst",
        10,
        "4.2 危险冰湖对新藏公路的影响",
        "道路暴露",
        "将新藏公路的受损情境作为跨区对照，另查本地道路记录。",
        "history",
        "公路 路基 道路 损害",
        "极端降水事件",
        29,
        "e19ccbb7240e8c823a2f36b054ac567f327d1edbc1ad63134bbe3b0ba23846b3",
    ),
)
