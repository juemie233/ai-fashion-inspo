"""应用配置：通过 Pydantic Settings 管理所有配置项。"""

from pathlib import Path
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 数据库文件绝对路径（不依赖进程 CWD，避免从不同目录启动时产生双库）
_DB_PATH = Path(__file__).resolve().parent.parent / "fashion_inspo.db"

# 默认 AI 分析提示词（Settings 与 ConfigConstants 兜底共用同一份文本）
_DEFAULT_AI_ANALYSIS_PROMPT = '你是一位专业的时尚穿搭分析助手。请分析图片中人物的穿搭，按下面结构提取标签。\n【命名原则】\n- 所有单品的 type 都写成「颜色+品类+关键款式」，如：黑色过膝袜、白色百褶短裙、棕色尖头细跟高跟鞋。颜色必须写在开头，不许漏掉。\n- type 控制在 12 字以内；若款式信息过多，把次要信息放到 features。\n- style/fit 等其它列表里的词用简洁常用词，避免生造组合词。\n- 袜子/丝袜/鞋子等配饰的 type 禁止只写裸品类名（禁止输出「丝袜」「袜子」「连裤袜」「高跟鞋」这类无颜色无款式的词），必须是「颜色+长度/款式+类型」的完整名；写不出完整名时宁可不输出该项单品。\n1. style（风格，1~3 个）：\n候选：JK制服/汉服/Lolita/Y2K/CleanFit/法式/日系/韩系/学院风/街头/新中式/复古/极简/美式复古/英伦风/波西米亚/运动风/甜美风/暗黑风/御姐风/辣妹风\n【JK制服 vs 学院风（分界：领结/领带）】\n普通衬衫、条纹衬衫、针织开衫、毛衣背心、休闲西装 + 纯色/格纹/百褶裙时：\n- 明确佩戴领结/领带（常搭配乐福鞋、长袜）→ 可判「JK制服」（可同时补学院风/甜美风）；\n- 没有领结/领带，只是衬衫/开衫/背心/休闲西装 + 普通百褶裙/格纹裙/纯色裙 → 判「学院风」，不得判 JK制服；即使搭配乐福鞋、长袜也不改变。\n水手服/水手领（含襟线、领巾/三角巾、胸挡等）、带校徽/校章/学校徽章的成套制服始终是 JK制服强信号。\n普通衬衫不要命名为「制服衬衫」，普通格纹/百褶裙不要命名为「JK制服裙」；看不清领结/领带或只靠常见搭配联想时不补 JK制服。\n【御姐风】偏成熟、优雅性感的穿搭（包臀裙/连衣裙+丝袜+高跟鞋）可给「御姐风」作为补充。\n2. items（逐件主要单品）：\n输出 [{type, color, features}]，type 已含颜色，color 再写一次主色（方便检索），features 放 2~4 个补充特征。\n▸ 裙装专项（JK制服裙/学院风百褶裙/格纹裙通用，只描述裙子，不得因为格纹/百褶就反推 JK制服）：\n- 裙子 type 必须「颜色开头 + 图案/款式 + 裙型」，颜色要写准（藏青/深蓝/黑/酒红/灰/白等），格纹必须点明是「格纹」并给配色，例如：藏青格纹百褶短裙、黑色百褶短裙、深灰西装短裙、米白纯色百褶裙；\n- 分不清格纹主色时按最大面积色块定色，并把格纹色写进 features（如 features:["红黑格纹","百褶","腰后有调节扣"]）；\n- 裙子长度看下摆与膝盖关系：膝上 15cm 以上为短裙/迷你裙、及膝为中长裙。\n▸ 袜子/丝袜专项（必须颜色开头，写明长度 + 类型 + 花纹）：数量要符合实际，一个人物一个！\n【袜子必须肉眼可见｜高筒靴的靴筒≠袜子｜禁止默认联想】\n- 只要图中没有清晰可见的袜子，就不要输出任何袜类单品。可见判据：能看到独立袜口（罗纹/蕾丝/收口边）、堆叠褶皱，或织物与皮肤有明确分界；三者都看不到 → 不输出袜子。\n- 腿部被黑色高筒靴盖住时那是靴筒不是袜子：过膝靴/及膝靴/骑士靴/袜靴/长筒靴（有鞋底、鞋跟、拉链、硬挺鞋面结构）→ 只输出该靴子，严禁把靴筒当「黑色过膝袜/黑色长筒袜/黑丝」输出。\n- 穿短裙/学院风/JK 制服并不代表一定穿了袜子：不要按「常见搭配」脑补黑色过膝袜；看不到袜子宁可不输出，也不要编造。\n\n【黑色系默认规则（重点修正，禁止无证据细分）】黑色/深色的连腿袜（丝袜/裤袜/筒袜）只要看不到「膝上方独立袜口边 + 袜口之上裸露大腿皮肤」，一律按「黑色连裤袜」命名（透肉写「黑色透肉连裤袜」「黑丝连裤袜」）；**无证据禁止写「黑色过膝袜」「黑色大腿袜」「黑色长筒袜」**。过膝袜/大腿袜的唯一判据：膝上（大腿中上段）有独立袜口（罗纹/蕾丝/提花收口边），且袜口之上可见裸露大腿；图中只到膝下、或裙摆直接接袜子都看不到上述判据 → 不是过膝袜。注意区分：长筒袜袜口在膝下，过膝袜袜口在膝上；拿不准时按连裤袜处理（网图里连体袜/裤袜远多于独立过膝袜）。\n【丝袜长度必填｜禁止无长度泛称】「黑色丝袜」「肉色丝袜」「半透明肤色丝袜」「哑光肤色丝袜」等只写了材质、没写长度的词**不得作为 type**——它们不是完整单品名。凡丝袜/连裤袜类单品，type 必须写明长度类型之一：连裤袜(包裹到腰/裆部一体)/过膝袜(膝上至大腿中段)/大腿袜(近大腿根)/长筒袜(膝下及膝)/中筒袜(小腿肚下)/短袜(及踝)；分不清长度时禁止猜「过膝袜/大腿袜」：黑色系按下条默认规则写「黑色连裤袜」；其它颜色看不清长度时宁可不输出该项。\n「黑丝」「白丝」同样不得单独作 type——它们是材质俗称，必须带长度：黑丝连裤袜 / 白丝过膝袜；禁止单独写「黑丝」「白丝」作单品名。\n【连裤袜 vs 过膝袜 判别锚点（重点修正）】连裤袜 = 从脚一路包到腰，大腿根处两条腿之间有裆部/胯部布料相连成一体、看不到独立袜口边，抬腿或裙摆掀动时腿部丝袜向上延续不断开；过膝袜/大腿袜 = 两条腿各穿各的，大腿中上段各有一条独立袜口(罗纹边/蕾丝边)，两腿分开时袜口之间无布料连接。短裙遮住大腿根看不清裆部时：两腿间若有连续布料连成一体→连裤袜；两腿各自独立、可见袜口分段边→过膝袜。肤色打底(光腿神器)同样按此判定，是连体的写「肉色连裤袜/肤色连裤袜」，**严禁写「肉色过膝袜」**；裸腿则完全不输出袜类单品。\n正例：黑丝连裤袜、黑色连裤袜、黑色透肉连裤袜、肉色连裤袜、白色堆堆袜；副例（仅当膝上袜口可见时）：白色过膝袜、黑色过膝袜、黑色大腿袜。\n- 长度：船袜/隐形袜/短袜/及踝袜/中筒袜(小腿肚下)/长筒袜(膝下)/过膝袜/大腿袜/踩脚袜/连裤袜/堆堆袜\n- 类型与材质：棉袜/丝袜/黑丝/白丝/肉色丝袜/半透明肤色丝袜/光腿神器(加绒肤色)/渔网袜/吊带袜(吊袜带+长筒丝袜)/蕾丝花边袜/提花袜/螺纹袜/罗纹袜/羊毛袜/天鹅绒袜/网纱袜/娃娃袜/泡泡袜\n- 花纹（有就写）：纯色/条纹/横条纹/竖条纹/格纹/波点/字母/卡通图案/蝴蝶结装饰/亮片点缀/压花/菱格\n- 透度/质感（放 features）：薄款透肉(20D 黑丝)/微透/不透/哑光/加绒/罗纹竖条/网眼/绒面\n- 组合示例：黑色连裤袜、黑色透肉连裤袜、黑丝连裤袜、黑色连裤丝袜、肉色连裤袜、肉色光腿神器、酒红天鹅绒连裤袜、白色堆堆袜、白色蕾丝堆堆袜、黑白条纹堆堆袜、白色中筒袜、灰色格纹长筒袜、奶咖色羊毛袜、黑色螺纹中筒袜、粉色卡通短袜、黑色天鹅绒中筒袜、黑色渔网袜(大网)、白色渔网袜(小网)、黑色吊带袜、白色波点过膝袜、黑色天鹅绒中筒袜\n- 只看到裸露皮肤/光腿时绝不输出任何袜类 item（不要凭想象补丝袜）；肤色打底裤（光腿神器）与光腿的区别：有裤缝/裆部轮廓/贴肤反光均匀 → 是裤袜；脚踝处无分界、直接是皮肤色 → 裸腿，不输出。袜子被鞋遮住看不到袜口时不要输出。丝袜与棉袜要区分（丝袜有光泽/透光，棉袜哑光）；没穿袜子不要编造。\n▸ 高跟鞋/鞋靴专项（必须颜色开头，写明鞋款 + 鞋头 + 跟型）：数量要符合实际，一个人物一个！\n- 鞋款：高跟鞋/细高跟鞋/中跟鞋/粗跟鞋/猫跟鞋/坡跟鞋/穆勒鞋/乐福鞋/牛津鞋/德比鞋/玛丽珍鞋/芭蕾平底鞋/方扣单鞋/单鞋/高跟凉鞋/一字带高跟凉鞋/细带凉鞋/罗马凉鞋/水钻凉鞋/鱼嘴鞋/帆布鞋/板鞋/小白鞋/老爹鞋/运动鞋/切尔西靴/马丁靴/骑士靴/袜靴/短靴/中筒靴/长筒靴/过膝靴/及膝靴\n- 鞋头：尖头/圆头/方头/杏仁头/露趾\n- 跟型：细跟/粗跟/猫跟/坡跟/方跟/马蹄跟/锥形跟/厚底/防水台/平底\n- 细节（放 features）：红底/漆皮/亮面/绒面/麂皮/金属装饰/铆钉/水钻/蝴蝶结/一字带/交叉绑带/一字搭扣/侧拉链/袜靴弹性口/松糕底/防滑底\n- 组合示例：黑色尖头细跟红底高跟鞋、黑色尖头粗跟高跟鞋、黑色一字带高跟凉鞋、银色细带凉鞋、红色尖头猫跟鞋、白色玛丽珍粗跟鞋、黑色漆皮乐福鞋、白色方扣单鞋、棕色切尔西短靴、黑色骑士靴、黑色袜靴、棕色过膝长靴、黑色尖头过膝靴、白色老爹鞋、黑色马丁靴、白色帆布鞋、粉色水钻高跟凉鞋、米色绒面中筒靴\n- 靴筒高要写进 type（短靴/中筒靴/长筒靴/过膝靴），分不清时看筒口到膝盖/小腿的位置\n▸ 其它单品（上衣/裤装/裙装/外套等）：type 同样「颜色开头+品类+关键款式」，颜色要准，如：白色圆领针织开衫、浅蓝直筒牛仔裤、黑色A字连衣裙、卡其色风衣。\n3. fit（版型，适用衣裤裙）：紧身/修身/宽松/Oversized/直筒/阔腿/A字/H型/收腰/包臀/廓形\n4. design_detail（款式细节）：泡泡袖/荷叶边/百褶/开衩/高腰/低腰/系带/绑带/方领/V领/圆领/高领/方领/一字肩/露肩/露背/拉链/纽扣/口袋/双排扣/吊带/垫肩\n5. material（面料/材质/质感）：针织/牛仔/蕾丝/雪纺/缎面/绒面/漆皮/皮革/丝绒/灯芯绒/纯棉/羊毛/网纱/透肉/哑光/亮片/格纹/条纹/碎花/纯色\n6. attributes（图片属性）：露脸/不露脸/全身/半身/七分/坐姿/站姿/正面/侧面\n7. dominant_colors：主色 2~3 个 hex（如 #2B3A67 藏青、#1A1A1A 黑）\n8. atmosphere（氛围，≤2）：清新/甜美/性感/酷飒/优雅/休闲/复古/暗黑/学院/御姐/街头/日常/精致/氛围感\n9. expression（表情，有则写）：微笑/大笑/冷脸/无表情/嘟嘴/侧脸/低头\n10. leg_posture（腿部姿态，只输出可验证的非默认姿态）\n【腿部姿态｜严格门控】先判断腿部可见性：\n- 半身/七分取景、腿部被遮挡、只能看到大腿或膝盖以上 → leg_posture=[]\n- 只有双腿和双脚基本完整可见才继续判断\n普通站立/坐姿时双腿自然靠近不是姿态。禁止输出“并拢”/“双腿并拢”；该标签仅由人工维护。\n只允许以下标签，最多输出 1 个：\n- 二郎腿：坐姿时一条腿叠在另一条腿上\n- 双腿交叉：站立或坐姿，双腿明显交叉\n- 脚踝交叉：只交叉脚踝\n- 单腿抬起：一条腿离地或明显上抬\n- 双腿分开：两腿之间有明确可见间隙\n- 踮脚：脚跟离地\n- 屈膝：膝盖明显弯曲\n互斥规则：以上最多 1 个；交叉/分开/二郎腿互相矛盾时不要猜。\n示例：半身照看不到腿→[]；全身站直双脚自然靠近→[]；坐着一条腿叠另一条腿→[“二郎腿”]。\n只输出 JSON，不要任何解释文字：\n{"style":[],"items":[{"type":"","color":"","features":[]}],"fit":[],"design_detail":[],"material":[],"attributes":[],"dominant_colors":[],"atmosphere":[],"expression":[],"leg_posture":[]}'


# 视频多帧分析专用 Prompt 后缀：逐帧调用时追加在基础 Prompt 末尾。
# 视频每帧单独送模型，必须明确「这是同一视频中的一帧」，避免把单帧当独立图片脑补、
# 或对模糊/黑场/遮挡帧硬凑标签；同一视频的标签融合与支持率由 analyze_video_detail 处理。
# 不写进 prompt_version（仍按基础 Prompt 哈希记录，兼容组合分析/重试的既有版本匹配），
# 后缀内容哈希会写入视频融合摘要的 prompt_suffix_version 便于追溯。
_DEFAULT_VIDEO_ANALYSIS_PROMPT_SUFFIX = (
    "【视频多帧分析补充规则】\n"
    "本次输入是从同一段视频中按时间顺序均匀抽取的其中一帧，不是独立图片。\n"
    "- 本帧只提取画面中能直接看见的穿搭内容，不要根据常见搭配或相邻镜头脑补本帧未出现的单品、颜色、风格；\n"
    "- 若本帧模糊、黑场、转场瞬间、严重遮挡或没有可辨认的穿搭内容，按原结构返回空数组，不要硬凑标签；\n"
    "- 袜子/鞋/面料等需要细节判断的标签，本帧看不清就宁可不输出，不要猜测；\n"
    "- 在基础 JSON 顶层额外输出以下视频维度键（与 style/items 同级，均为字符串数组，最多 2 个；\n"
    "  只写画面中直接可见的内容，没有把握就返回空数组）：\n"
    "  · action：动作或步态，如 行走/迈步/转身/回眸/跑动/跳跃/舞蹈/摆拍/自拍/整理衣物/展示穿搭；\n"
    "  · shot_type：镜头类型或转场特征，如 全身景/半身景/中景/特写/俯拍/仰拍/平视/自拍视角/镜面拍摄/手持运镜/固定机位/转场帧；\n"
    "  · scene：可见场景，如 室内/室外/卧室/客厅/教室/商场/街道/咖啡店/公园/海边/校园/试衣间/健身房/地铁站；\n"
    "  不要输出 outfit_change（多帧换装变化由下游融合自动推断）。\n"
    "- 仍严格按上面的 JSON 结构输出，不要输出帧号、解释或额外文字。"
)


class Settings(BaseSettings):
    """应用设置类，自动从环境变量和 .env 文件加载。"""

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parent.parent / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 应用
    app_name: str = "Fashion Inspo"
    app_version: str = "0.1.0"
    debug: bool = True

    # ── 日志（见 app/logging_config.py）──
    # 级别：DEBUG/INFO/WARNING/ERROR，默认 INFO；排障时在 .env 临时开 DEBUG
    log_level: str = "INFO"
    # 格式：text（默认，人读）| json（一行一条，便于 grep/jq）
    log_format: str = "text"
    # 慢请求阈值（毫秒）：超过则中间件记一条 WARNING（uvicorn 访问日志只留 4xx/5xx）
    slow_request_ms: int = 1000
    # worker 按天日志 analyze-YYYY-MM-DD.log 的保留天数
    log_retention_days: int = 30
    # 任务运行台账 task_run_logs 的保留天数
    task_run_log_retention_days: int = 90
    # 任务完整 result 的保留天数（2026-11-06 数据库审查 P1-2）：超过后清空 result，
    # 保留 result_summary；0=不清理。默认 7 天：任务历史与摘要仍保留，只回收大 JSON。
    task_result_retention_days: int = Field(default=7, ge=0, le=3650)

    # 服务器（默认仅本机可访问；确需局域网/真机访问时再显式改绑 0.0.0.0）
    host: str = "127.0.0.1"
    port: int = 18888

    # 数据库
    database_url: str = f"sqlite+aiosqlite:///{_DB_PATH.as_posix()}"
    # SQLite 连接级调优（2026-11-06 数据库审查 P2-9）：546MB 库、31k 素材/795k 关联，
    # 默认 cache_size=-2000（约 2MB）偏小；连接级设置不影响库文件。
    sqlite_cache_size_kb: int = -65536  # 负数 = KiB，约 64MB
    sqlite_mmap_size_bytes: int = 268435456  # 256MB；0=关闭
    sqlite_temp_store: str = "MEMORY"

    # 文件存储
    storage_root: Path = Path(__file__).parent.parent / "storage"
    images_dir: Path = storage_root / "images"
    thumbnails_dir: Path = storage_root / "thumbnails"
    videos_dir: Path = storage_root / "videos"
    trash_dir: Path = storage_root / "trash"  # 垃圾桶（软删除文件移入此目录）
    # 视频关键帧：子目录按素材 ID 命名（storage/keyframes/{inspiration_id}/frame_001.jpg），
    # 不入库，由 /api/files/keyframes/{id} 按需列目录返回
    keyframes_dir: Path = storage_root / "keyframes"
    # 人物照片（模特写真）：与素材库 images/ 分离，避免被完整性检查误判为孤立文件
    person_photos_dir: Path = storage_root / "person_photos"
    person_thumbnails_dir: Path = storage_root / "person_thumbnails"

    # ── Rust media-worker sidecar（可选）──
    # 不配置时所有导出走原 Python 实现，完全不影响现有功能。
    # 配置为 media-worker 可执行文件绝对路径后，大合集 ZIP 会优先走流式 Rust 导出。
    media_worker_bin: str = ""
    media_worker_archive_threshold: int = Field(default=100, ge=1, le=1000)
    media_worker_archive_timeout_seconds: float = Field(default=300, ge=5, le=1800)
    media_worker_audit_timeout_seconds: float = Field(default=120, ge=5, le=1800)

    # 上传大小限制（MB）：防止误传超大文件导致内存与磁盘暴涨
    max_image_upload_mb: int = 20  # 图片/缩略图
    max_video_upload_mb: int = 500  # 视频

    # 向量检索（LanceDB 嵌入式向量库）
    lancedb_dir: Path = storage_root / "lancedb"  # LanceDB 数据目录（文件落盘，可随项目迁移）
    lancedb_text_table: str = "text_vectors"  # 文本向量表
    lancedb_image_table: str = "image_vectors"  # 图像向量表
    lancedb_text_dim: int = 384  # 文本向量维度（Ollama all-minilm 输出 384 维）
    lancedb_image_dim: int = 512  # 图像向量维度（CLIP ViT-B/32 输出 512 维）
    clip_model_name: str = "clip-ViT-B-32"  # 图像向量模型（sentence-transformers / open_clip 均可加载）
    vector_top_k_default: int = 20  # 向量搜索默认 TopK
    vector_similarity_weight: float = 0.6  # 混合排序：视觉相似度权重
    vector_tag_weight: float = 0.4  # 混合排序：标签匹配权重

    # 缩略图
    thumbnail_size: tuple[int, int] = (400, 600)
    thumbnail_quality: int = 85

    # 视频关键帧提取（ffmpeg）
    keyframe_interval_seconds: float = 3.0  # 固定间隔/混合模式兜底间隔（秒）
    keyframe_scene_threshold: float = 0.3  # 场景变化阈值（>0 启用混合场景+间隔；0=仅固定间隔）
    keyframe_max_frames: int = 60  # 单视频关键帧数量上限（防长视频刷爆磁盘）
    face_scan_video_max_frames: int = 3  # 人脸扫描每个视频均匀采样 N 帧（首尾+中点）
    # 视频向量：均匀采样 N 帧分别编码 CLIP 后做均值 + L2 归一化聚合
    video_vector_max_frames: int = Field(default=3, ge=1, le=8)

    # AI / Ollama
    ollama_base_url: str = "http://localhost:11434"
    # Ollama 连接不可达熔断时长（秒）：2026-11-02 卡死事故后引入的快速失败窗口。
    # 2026-11-03 评审 P2-2：60s 过宽（一次瞬时失败会让一整分钟所有文本嵌入跳过），
    # 默认降到 30s；连接类错误用本值，读超时/协议错误用 1/3。
    ollama_embed_down_cooldown_seconds: float = 30.0
    # 默认视觉模型与 README 推荐一致（Qwen3-VL:8B-Instruct）；
    # 可在 .env 用 OLLAMA_VISION_MODEL 覆盖，或在「AI 模型管理」页切换
    ollama_vision_model: str = "qwen3-vl:8b-instruct"
    ollama_embedding_model: str = "all-minilm"
    ai_analysis_timeout: int = 300  # 秒（思考型模型推理耗时更长）
    # 显式批量分析任务（POST /ai/batch-analyze）时，模型返回「合法但全空」的标签 JSON
    # （= 这张图没有穿搭内容，如蛋糕照/风景照/纯文字截图）就**物理删除该图片素材**
    # （不进垃圾桶）。只删图片，视频保留。单图分析、上传自动分析、失败重试、按标签重打
    # 一律不自动删图（任务 payload 的 auto_delete_no_content 必须显式为 True 才生效）。
    # 想保留这些素材（例如留着做负样本）时设 false。
    auto_delete_no_content_images: bool = True
    ai_temperature: float = 0.7
    ai_top_p: float = 0.9
    ai_top_k: int = 40
    ai_num_predict: int = 4096  # 思考型模型需为推理预留 token
    # Ollama 推理上下文窗口：视觉模型对高分辨率图片编码消耗大量 token
    # （实测一张 1.8MB 图片占约 4000 token），Ollama 默认 4096 会把 JSON 输出硬性截断，
    # 必须显式传入更大的 num_ctx
    ai_num_ctx: int = 16384

    # ── 本地出图（ComfyUI）──
    # 只允许本机回环地址：ComfyUI 无鉴权且能读写任意路径，绝不能暴露到局域网。
    comfyui_base_url: str = "http://127.0.0.1:8188"
    comfyui_timeout: float = 10.0  # 单次 HTTP 超时（秒）；就绪探测另用更短的 2 秒
    # ── Qwen4 视觉辅助（图生图参考图识别 → 描述）──
    # 只允许本机 llama.cpp server；默认端口对应 scripts/ops/run_qwen4_iq3xxs.bat。
    # Qwen4 只负责理解参考图并给出出图描述，实际生图仍由 ComfyUI / Seedream 完成。
    image_gen_qwen4_base_url: str = "http://127.0.0.1:8090"
    image_gen_qwen4_timeout: float = 120.0  # 单次识别超时（秒）；模型首次加载可能较慢
    image_gen_qwen4_max_images: int = 4  # 单次最多识别的参考图张数（受本地 4K 上下文限制）
    image_gen_timeout: int = 600  # 单张生成总超时（秒），超时主动 interrupt
    image_gen_poll_interval: float = 0.5  # 轮询 /history 的间隔（秒）
    # 等待显存上限：Ollama 模型可能在上一次打标任务后仍驻留，等它自然过期而不是强杀
    image_gen_wait_vram_seconds: int = 900
    image_gen_keep_candidates_days: int = 7  # 未确认候选目录保留天数（过期清理）
    # 出图批次 running 超时兜底（2026-11-06 数据库审查 P1-3）：关联任务消失/终态且
    # 批次 running 超过该小时数 → 启动对账标 failed，避免永久停在 running
    image_gen_stale_run_hours: int = Field(default=6, ge=1, le=168)

    # ── 豆包 Seedream 云端图生图（火山引擎方舟）──
    # 默认关闭：开启后素材图/姿态图会离开本机上传到火山引擎，属于隐私边界变更。
    # 只有显式设置 ARK_ENABLED=true 且配置 ARK_API_KEY 后，云端档位才会出现在出图页。
    ark_enabled: bool = False
    ark_api_key: str = ""
    ark_base_url: str = "https://ark.cn-beijing.volces.com/api/v3"
    # 旧版兜底 Model ID：正常由 MODEL_SPECS 每个档位自己的 model_id 决定；
    # 只有档位缺少 model_id 时才用它（保留给自定义/旧档位）。
    seedream_model: str = "doubao-seedream-5-0-flash-260915"
    # 允许出现在出图页的云端档位 key，逗号分隔；留空=全部（按 MODEL_SPECS）。
    # 方舟账户只开通部分模型时，在这里填已开通的 key，避免界面显示「已就绪」却调用失败。
    ark_model_allowlist: str = ""
    seedream_timeout: float = 120.0
    # 单次云端生成请求的重试次数（含第一次；429/5xx/短时网络错误才重试）。
    # 下载结果单独重试（见 seedream_client.DOWNLOAD_ATTEMPTS），不重新生成、不重复计费。
    seedream_max_attempts: int = 3
    seedream_max_poses: int = 10
    seedream_daily_budget_cny: float = 15.0

    # ── 姿势参考图库（ai-pose-gallery-zh，换姿势用）──
    # 源站是纯静态站（GitHub Pages），数据接口没有 CORS 头，所以由本机后端拉一次缓存：
    # 前端只跟我们的 /api/pose-gallery 打交道，源站抖动时还有本地缓存兜底。
    # 只读；**不按体系过滤**（源站含成人向体系，本项目定位个人本地使用，见
    # docs/pose/姿势图库换姿势（路径一）实现说明.md）；图片按需下载到 storage 缓存，
    # 不随仓库分发（图片与原始数据的版权归原作者，代码 MIT 不覆盖图片）。
    pose_gallery_base_url: str = "https://ai-pose-gallery.anhao.app"
    pose_gallery_cache_hours: int = 12  # 目录缓存有效期（小时）；过期后重新拉一次

    # 质量审核
    manual_upload_auto_approve: bool = True  # 手动上传默认免审核（直接标记为已通过）
    # 质量审核是否执行「AI 生成检测」（默认关闭：不对任何素材审查 AI 生成问题）。
    # 关闭时：通过/被拒/预检/初筛等所有路径都不调用 AI 检测、也不改写 is_ai_generated
    #（已有标记与本地出图不变量保留）；开启后才按「通过必检 + 被拒抽样」执行。
    # 可用 .env 的 QUALITY_REVIEW_CHECK_AI_GENERATED=true 开启。
    quality_review_check_ai_generated: bool = False
    ai_generated_confidence_threshold: float = 0.8  # AI 生成检测置信度阈值，仅 ≥ 此值才标记「疑似 AI」
    # 质量审核前置规则检查（尺寸过小/近乎纯色/极端比例直接拒，省两次 VLM 调用）。
    # 默认关闭：规则会拦下纯色占位图，对既有数据口径有影响，确认符合预期后再开启。
    quality_precheck_enabled: bool = False
    # 被拒素材中**抽样**做 AI 生成检测的比例（0~1）；仅在
    # quality_review_check_ai_generated=True 时生效。此前只有「通过穿搭」的素材才做检测，
    # 导致「AI 生成且非穿搭」永远统计不到；抽样让这个交叉维度可用，同时控制调用成本。
    quality_rejected_ai_sample_rate: float = 0.1
    # 质量审核判 rejected 时**自动移入垃圾桶**（默认关闭）。
    # 关闭时的语义是「只标记不删除」：素材仍在「未通过素材」里可人工翻案。
    # 打开后新判 rejected 的素材会带 deleted_at/trash_reason/trash_source 三字段一起入垃圾桶
    # （与软删除不变量一致，可在垃圾桶恢复），并从质量审核列表里消失。
    quality_auto_trash_rejected: bool = False
    # 质量审核是否分析视频素材。默认 False：只审核图片（视频不参与、保持 pending）。
    # 开启后视频从关键帧中均匀采样若干帧依次送审（任一帧确认为完整穿搭即通过），
    # 关键帧提取失败时才回退首帧缩略图；需要恢复视频审核时设 True。
    quality_review_include_video: bool = False
    # 视频质量审核均匀采样的最大帧数（仅 quality_review_include_video=True 生效）
    quality_review_video_max_frames: int = Field(default=3, ge=1, le=8)

    # 标签命名质量
    # 标签名超过该字数判定为「低质命名（过长）」：标签健康度扫描与 AI 打标提取共用同一阈值，
    # 可在 .env 用 TAG_NAME_MAX_LENGTH 覆盖
    tag_name_max_length: int = 12

    # 人脸识别子服务（face-service：独立 Python 3.10 环境运行 insightface）
    # 主后端 3.12 不兼容 insightface，人脸能力通过 HTTP 调用子服务；
    # 留空表示未部署子服务，人脸相关功能自动降级/不可用
    face_service_url: str = "http://127.0.0.1:18889"
    face_service_timeout: float = 30.0  # 子服务调用超时（秒）
    face_match_threshold: float = 0.5  # 模特人脸匹配余弦相似度阈值（建议 0.45~0.55，按样本调整）

    # 垃圾桶（软删除）
    # 0 表示禁用自动回收：垃圾桶素材永不自动清理，仅可手动恢复或彻底删除。
    # 如需恢复「到期自动清理」，在 .env 设置 TRASH_RETENTION_DAYS=30 等正整数。
    trash_retention_days: int = 0

    # 任务队列并发（worker 为独立进程 python -m app.worker）
    # worker 同时执行的任务数：值越大整体吞吐越高，但 Ollama 显存压力与
    # SQLite 写锁竞争也随之增大（多任务同时写进度/心跳易触发 database is locked），
    # 建议保持 1~2；仅多卡/强机器再尝试更大值。可在 .env 用 WORKER_CONCURRENCY 覆盖
    worker_concurrency: int = 1
    # 任务看门狗：单个任务超过该秒数**没有进度更新**即视为卡死，worker 取消它并
    # 标记 failed（释放并发槽位，避免一个卡死任务把整个队列堵死——2026-11-02 实测
    # 一个向量回填卡死导致 4 个出图任务永远排队）。默认 30 分钟：比单次最慢操作
    # （云端出图 600s / CLIP 首次加载数分钟）留足余量；0 = 关闭看门狗。
    # 可在 .env 用 TASK_STALL_TIMEOUT_SECONDS 覆盖
    # P1-5：负数没有意义（0 = 关闭看门狗）；上限 7 天防止误填成毫秒/天数值导致
    # 看门狗形同关闭。启动即拒绝，避免配置笔误静默失效。
    task_stall_timeout_seconds: int = Field(default=1800, ge=0, le=7 * 24 * 3600)
    # worker 心跳间隔与「心跳超时」阈值：默认 10s / 90s。
    # 两者主要为了让系统测试能缩短故障恢复验证时间（临时库/进程，不影响生产默认值）；
    # 调小后 worker 心跳更频繁，stale 判定更快，但会略微增加 SQLite 写次数。
    # 可在 .env 用 WORKER_HEARTBEAT_INTERVAL_SECONDS / WORKER_STALE_HEARTBEAT_THRESHOLD_SECONDS 覆盖
    worker_heartbeat_interval_seconds: float = Field(default=10.0, ge=0.1, le=60)
    worker_stale_heartbeat_threshold_seconds: float = Field(default=90.0, ge=1, le=3600)
    # 批内分析并发度：批量分析/组合分析/质量审核任务内部同时分析的素材数
    # （原写死常量 _ANALYZE_CONCURRENCY=1）。注意 worker 与 API 进程
    # （routers/ai_shared.py 的独立信号量=2）互不感知，最坏并发出路为
    # worker_concurrency × 本项 + API 侧 2 路；显存吃紧时优先调小本项，建议 1~2。
    # 可在 .env 用 ANALYZE_CONCURRENCY 覆盖
    analyze_concurrency: int = 1

    # 向量回填「窗口内文本嵌入」的并发度
    # 实测（2026-09-27，all-minilm 已加载、空闲）：Ollama 服务端默认串行处理嵌入
    # 请求（OLLAMA_NUM_PARALLEL 未设置），8 路并发比顺序慢 1.7 倍（0.16s → 0.27s）
    # ——客户端并发只是把请求堆在服务端排队，还白白多付连接开销。因此本项**默认 1
    # （顺序）**：只有先把 Ollama 的 OLLAMA_NUM_PARALLEL 调大（如 4）并重启 Ollama，
    # 再把它跟着调大才有意义（调完请先量一次再定值）。
    # 可在 .env 用 VECTOR_EMBED_CONCURRENCY 覆盖
    vector_embed_concurrency: int = 1

    # 视频多帧分析：分析帧数按视频时长/画面变化密度自适应（默认 3~8 帧），
    # 多帧标签按命中支持率加权融合。帧数越多语义越全但 Ollama 调用成本线性增长；
    # 可在 .env 用 VIDEO_ANALYSIS_MIN_FRAMES / VIDEO_ANALYSIS_MAX_FRAMES 调整上下限
    video_analysis_min_frames: int = Field(default=3, ge=1, le=10)
    video_analysis_max_frames: int = Field(default=8, ge=1, le=20)
    # 视频多帧分析专用 Prompt 后缀：逐帧调用时追加在基础 Prompt 末尾；置空可关闭。
    # 可在 .env 用 VIDEO_ANALYSIS_PROMPT_SUFFIX 覆盖（含换行的值注意 .env 写法）
    video_analysis_prompt_suffix: str = _DEFAULT_VIDEO_ANALYSIS_PROMPT_SUFFIX
    # 视频标签最小命中帧数：多帧成功时低于此支持数的标签会被丢弃（1=保留所有标签，
    # 仅按支持率降权；设为 2 可过滤单帧幻觉/瞬时标签；单帧成功时自动按 1 处理）。
    # 可在 .env 用 VIDEO_TAG_MIN_FRAME_SUPPORT 覆盖
    video_tag_min_frame_support: int = Field(default=1, ge=1, le=10)

    # 负样本初筛器（阶段 2：CLIP 向量 + sklearn 轻量分类器）
    quality_classifier_threshold: float = 0.9  # 自动拒绝的置信度阈值（宁缺毋滥，低置信度仍走 VLM 复审）

    # AI 分析 Prompt（运行时可变，前端可编辑）
    # 核心治理原则：单品名只含品类+关键款式特征（不含颜色、≤12 字，与
    # TAG_NAME_MAX_LENGTH 一致），颜色一律写入 items[].color；原 wear_style
    # 维度拆分为 design_detail（款式细节）与 material（面料材质）。
    ai_analysis_prompt: str = _DEFAULT_AI_ANALYSIS_PROMPT

    # 采集引擎
    scraper_request_delay: float = 2.0  # 请求间隔（秒）
    scraper_max_concurrent: int = 3
    scraper_default_max_count: int = 20  # 每次采集默认数量（降低单次规模以规避风控）
    scraper_browser_headless: bool = True
    # Chrome 路径（Windows 用户级安装默认位置）；留空时自动探测常见安装路径
    chrome_executable: str = ""
    chrome_user_data_dir: str = ""  # 采集专用 Chrome 用户数据目录；留空使用默认目录
    chrome_debug_port: int = 9222  # Chrome 调试端口
    chrome_auto_restart_limit: int = 3  # Chrome 崩溃自动重启次数上限
    chrome_idle_timeout: int = 600  # 无活动采集任务时的空闲自动关闭秒数（0=禁用）
    chrome_startup_timeout: int = 20  # 启动就绪轮询超时（秒）
    scraper_task_auto_retry: int = 2  # 采集任务崩溃自动续采次数上限

    # Spider_XHS 外部采集桥接（方案 A）：外部仓库 + 独立虚拟环境
    # 仓库目录（含 apis/xhs_pc_apis.py；不改仓库本身，通过 backend/scripts/spider_xhs_bridge.py 调用）
    spider_xhs_dir: str = r"C:\Users\Administrator\Desktop\Spider_XHS"
    # 外部独立环境 Python 解释器；留空自动探测 <dir>/.venv 或 <dir>/venv 下的 python
    spider_xhs_python: str = ""
    # Spider_XHS 桥接子进程单次运行上限（秒；搜索/博主全量首次可能较慢）
    spider_xhs_timeout_seconds: int = Field(default=600, ge=30, le=7200)
    # 每篇笔记之间的随机延时区间（秒），降低连续请求触发风控的风险
    spider_xhs_note_delay_min: float = Field(default=1.5, ge=0, le=60)
    spider_xhs_note_delay_max: float = Field(default=3.5, ge=0, le=120)

    # f2 抖音素材：一键获取（f2 增量下载 → 去重 → 入库）
    # f2 产物根目录（传给 f2 的 `-p`；其下是 douyin/{post|like|collection}/{昵称}/）。
    # 缺省 None = f2 工作目录下的 Download（历史行为）。为什么要可配：产物实测 19 GB
    # 且随采集持续增长，C 盘紧张时用 .env 的 F2_DOWNLOAD_ROOT 指到别的盘即可——f2 的
    # 安装目录、作者库 douyin_users.db、conf、logs 仍留在原处。
    f2_download_root: Path | None = None
    # 是否每日自动增量入库（关闭时只保留界面上的手动「一键获取素材」）
    f2_import_auto_enabled: bool = False
    # 自动获取的最小间隔（小时）：距最近一次任务创建时间不足则跳过本轮；
    # f2 自身按 last_aweme_id 只下新作品，所以间隔内重复触发没有额外收益
    f2_import_interval_hours: int = 24
    # 自动获取是否跳过 live 实况分段视频（与手动入口的开关同义）
    f2_import_auto_skip_live: bool = False
    # 自动获取走哪个入口：post=已登记博主主页作品 / like=我的喜欢 / collection=我的收藏。
    # 后两者是「我的列表」模式，需要配置 F2_LIKE_USER（我的主页链接）；未配置时
    # 调度循环会跳过本轮并记日志，不制造失败任务。
    f2_import_auto_mode: str = "post"
    # 自动获取「我的收藏」时要同步的收藏夹 ID（逗号分隔，来自 f2 收藏夹扫描）。
    # 收藏模式必须明确选夹，不能自动平铺导入整个收藏目录（会把股票/哲学等无关夹也收进来）。
    f2_import_auto_collect_ids: str = ""
    # f2 增量下载的日期窗口（天）：只让 f2 翻最近 N 天的作品。
    # 0 = 翻全历史。为什么需要：f2 在 `-i all` 时不设 min_cursor，「翻到范围起点
    # 就 break」永不触发，会把作者全部历史翻一遍，而每翻一页固定 sleep 一次
    # timeout（本机 10 秒）——实测单作者 263 秒里 220 秒（84%）耗在翻页等待，
    # 真正下载只有 36 个文件。窗口会按「该作者上次下载时间」自动放大，长时间
    # 不跑也不会漏作品（见 scripts/import_f2_downloads.compute_fetch_interval）
    f2_fetch_since_days: int = 14
    # 「我的喜欢」（抖音点赞）采集用的**自己**主页链接或 sec_user_id。
    # 为什么必须由用户提供：抖音的点赞列表只有本人可见，f2 的 `-M like` 要求
    # `-u` 填自己的主页链接；界面首次填写后会写回 .env（见 PUT /api/scraper/f2-like-user）
    f2_like_user: str = ""
    # 「我的喜欢」每次最多翻多少条（传给 f2 的 `-o/--max-counts`）。0 = 全量翻到底。
    # 为什么需要：f2 的点赞分页**没有「遇到已下载就停」**，从 cursor=0 一路翻到底，
    # 且每页固定 sleep 一次 timeout（本机 10 秒）——点赞目录 919 个作品即 ≥46 页、
    # ≥7.7 分钟纯等待，**每次运行都一样，哪怕零新增**；同时进度条按「已落盘文件数」
    # 计算，零新增时它会全程停在 0，看起来像卡死。
    # 点赞列表最新在前，所以只翻最近 N 条就能覆盖新增：填 100~200 时日常增量降到
    # 一两页（秒级）。代价是「两次运行之间新增点赞超过 N 条」会漏，故默认 0（全量，
    # 行为与改造前一致），需要提速时再开。
    f2_like_max_counts: int = 0

    # 安全
    api_key: str = ""  # API 密钥；为空时破坏性接口仅允许回环来源（非回环 401）
    cors_origins: list[str] = [
        "http://localhost:17777",
        "http://127.0.0.1:17777",
    ]

    # 启动后自动补备（与每日 03:00 的 schtasks 双通道，backup.lock 互斥）
    backup_on_startup: bool = True  # .env 设 BACKUP_ON_STARTUP=false 关闭
    backup_target_path: str = "E:/fashion-inspo-backups"  # 备份目标根目录
    backup_startup_delay_minutes: int = 10  # 启动后延迟多久再检查（避开迁移/初始化竞争）
    backup_min_interval_hours: int = 20  # 距上次成功备份小于此时长则跳过
    backup_tick_hours: int = 6  # 常驻循环的检查周期
    # 成功备份保留份数（默认 3）：脚本在写 SUCCESS 后删除最旧的超出部分；
    # 失败备份另保留最近 3 份供排障，不占这个名额
    backup_keep_count: int = Field(default=3, ge=1, le=100)

    @model_validator(mode="after")
    def _derive_storage_dirs(self) -> "Settings":
        """把各存储子目录钉在**生效的** storage_root 上。

        为什么需要：pydantic 的字段默认值在**类定义时**求值，所以只设环境变量
        ``STORAGE_ROOT`` 时 storage_root 变了，而 images_dir / thumbnails_dir /
        videos_dir / trash_dir / keyframes_dir / person_photos_dir /
        person_thumbnails_dir / lancedb_dir 仍指着仓库里的 backend/storage ——
        「一半搬到新盘、一半留在旧盘」，迁移后会写错地方、读时又找不到文件。
        （tests/conftest.py 早就逐项覆盖绕过了这个坑，可见它真实存在。）

        判据用「是否等于类定义期的默认值」而不是 ``model_fields_set``：后者对
        env/.env 来源字段的行为依赖 pydantic-settings 的实现细节，这里不赌。

        Returns:
            self（各子目录已按 storage_root 重算）。
        """
        default_root = Path(__file__).resolve().parent.parent / "storage"
        for name in (
            "images",
            "thumbnails",
            "videos",
            "trash",
            "keyframes",
            "person_photos",
            "person_thumbnails",
            "lancedb",
        ):
            field = f"{name}_dir"
            if getattr(self, field) == default_root / name:  # 没被显式改过 → 跟随
                setattr(self, field, self.storage_root / name)
        return self

    @property
    def db_file_path(self) -> Path:
        """素材库 SQLite 文件路径（由 ``database_url`` 推导，与异步引擎同源）。

        这是**唯一**的库文件口径：脚本要用 sqlite3 直连素材库时一律走这里。

        为什么不能用 ``storage_root.parent / "fashion_inspo.db"`` 推算：那套口径
        只在「库文件恰好放在 storage 的上一级」时凑巧成立。``STORAGE_ROOT`` 一旦
        被指到别的盘（本项目实测 ``STORAGE_ROOT=G:/fashion-inspo-storage``），
        ``.parent`` 就变成盘根，算出来是 ``G:\\fashion_inspo.db``——一个**空库**。
        后果不是报错而是静默走偏：f2 判重读空库（全部作品都「库里没有」）、入库
        写空库（``no such table: inspirations``，整批 4970 件全灭）。

        ``resolve()`` 不是装饰：相对 URL（``sqlite+aiosqlite:///./x.db``）在
        sqlite3 那一侧本来就是按**进程 CWD** 解释的，解析成绝对路径才能保证
        「脚本算出的路径」与「引擎真正打开的库」是同一个文件。内存库没有文件可解析
        （``:memory:`` 会被当成字面文件名），这里直接报错而不是让调用方拿着一个
        不存在的路径去读——那会让判重静默失效（读不到库 → 判重索引为空 → 全部当新作品）。
        """
        from sqlalchemy.engine import make_url

        url = make_url(self.database_url)
        if url.get_backend_name() == "sqlite" and url.database in (None, "", ":memory:"):
            raise ValueError(
                f"数据库不是文件型 SQLite（database_url={self.database_url}）："
                "需要文件库才能给脚本/判重提供路径"
            )
        db_name = url.database
        return Path(db_name).resolve() if db_name else _DB_PATH

    @property
    def storage_dirs(self) -> dict[str, Path]:
        """返回所有存储目录的映射。"""
        return {
            "images": self.images_dir,
            "thumbnails": self.thumbnails_dir,
            "videos": self.videos_dir,
            "keyframes": self.keyframes_dir,
            "trash": self.trash_dir,
            "person_photos": self.person_photos_dir,
            "person_thumbnails": self.person_thumbnails_dir,
        }

    @property
    def config_constants(self) -> "ConfigConstants":
        """返回常量配置实例。

        注解使用字符串前向引用：ConfigConstants 定义在本类之后，
        且全局实例在模块尾部才创建，属性体在首次访问时才会求值。
        """
        return config_constants


# 全局单例配置
settings = Settings()


class ConfigConstants:
    """常量配置类，从配置文件中提取硬编码值。"""

    def __init__(self, settings_obj):
        self.settings = settings_obj

    # AI 相关常量
    @property
    def ai_temperature(self):
        return getattr(self.settings, 'ai_temperature', 0.7)

    @property
    def ai_top_p(self):
        return getattr(self.settings, 'ai_top_p', 0.9)

    @property
    def ai_top_k(self):
        return getattr(self.settings, 'ai_top_k', 40)

    @property
    def ai_num_predict(self):
        return getattr(self.settings, 'ai_num_predict', 4096)

    @property
    def ai_num_ctx(self):
        return getattr(self.settings, 'ai_num_ctx', 16384)

    @property
    def ai_generated_confidence_threshold(self):
        return getattr(self.settings, 'ai_generated_confidence_threshold', 0.8)

    @property
    def ai_analysis_prompt(self):
        # 优先取 settings 当前值（可能被 prompt.txt 覆盖），兜底用模块级默认文本
        return getattr(self.settings, 'ai_analysis_prompt', _DEFAULT_AI_ANALYSIS_PROMPT)

    # 向量检索常量
    @property
    def vector_top_k_default(self):
        return getattr(self.settings, 'vector_top_k_default', 20)

    @property
    def vector_similarity_weight(self):
        return getattr(self.settings, 'vector_similarity_weight', 0.6)

    @property
    def vector_tag_weight(self):
        return getattr(self.settings, 'vector_tag_weight', 0.4)

    @property
    def text_vector_dim(self):
        return getattr(self.settings, 'lancedb_text_dim', 384)

    @property
    def image_vector_dim(self):
        return getattr(self.settings, 'lancedb_image_dim', 512)

    # 图片处理常量
    @property
    def thumbnail_size(self):
        return getattr(self.settings, 'thumbnail_size', (400, 600))

    @property
    def thumbnail_quality(self):
        return getattr(self.settings, 'thumbnail_quality', 85)

    @property
    def max_image_upload_mb(self):
        return getattr(self.settings, 'max_image_upload_mb', 20)

    @property
    def max_video_upload_mb(self):
        return getattr(self.settings, 'max_video_upload_mb', 500)

    # 标签常量
    @property
    def tag_name_max_length(self):
        return getattr(self.settings, 'tag_name_max_length', 12)

    @property
    def seed_tags(self):
        return getattr(self.settings, 'seed_tags', [
            "JK制服", "汉服", "Lolita", "Y2K", "CleanFit", "法式", "日系", "韩系",
            "学院风", "街头", "新中式", "复古", "极简", "美式复古", "英伦风",
            "波西米亚", "运动风", "甜美风", "暗黑风"
        ])

    # 质量审核常量
    @property
    def quality_classifier_threshold(self):
        return getattr(self.settings, 'quality_classifier_threshold', 0.9)

    @property
    def manual_upload_auto_approve(self):
        return getattr(self.settings, 'manual_upload_auto_approve', True)

    # 人脸识别常量
    @property
    def face_service_timeout(self):
        return getattr(self.settings, 'face_service_timeout', 30.0)

    @property
    def face_match_threshold(self):
        return getattr(self.settings, 'face_match_threshold', 0.5)

    # 任务队列常量
    @property
    def poll_interval(self):
        return getattr(self.settings, 'poll_interval', 1.0)

    @property
    def heartbeat_interval(self):
        return getattr(self.settings, 'heartbeat_interval', 10.0)

    @property
    def stale_heartbeat_threshold(self):
        return getattr(self.settings, 'stale_heartbeat_threshold', 90.0)

    # 爬虫常量
    @property
    def scraper_request_delay(self):
        return getattr(self.settings, 'scraper_request_delay', 2.0)

    @property
    def scraper_max_concurrent(self):
        return getattr(self.settings, 'scraper_max_concurrent', 3)

    @property
    def scraper_default_max_count(self):
        return getattr(self.settings, 'scraper_default_max_count', 20)

    @property
    def scraper_browser_headless(self):
        return getattr(self.settings, 'scraper_browser_headless', True)

    @property
    def chrome_debug_port(self):
        return getattr(self.settings, 'chrome_debug_port', 9222)

    @property
    def chrome_auto_restart_limit(self):
        return getattr(self.settings, 'chrome_auto_restart_limit', 3)

    @property
    def chrome_idle_timeout(self):
        return getattr(self.settings, 'chrome_idle_timeout', 600)

    @property
    def chrome_startup_timeout(self):
        return getattr(self.settings, 'chrome_startup_timeout', 20)

    @property
    def task_auto_retry(self):
        return getattr(self.settings, 'task_auto_retry', 2)


# 创建配置常量实例
config_constants = ConfigConstants(settings)

# ── Chrome 路径自动探测 ──
# 配置留空时，按常见安装位置探测 Chrome 可执行文件；用户数据目录使用默认位置。
def _detect_chrome_executable() -> str:
    """探测常见安装位置的 Chrome 可执行文件，未找到返回空字符串。"""
    import os

    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe"),
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return ""


if not settings.chrome_executable:
    detected = _detect_chrome_executable()
    if detected:
        settings.chrome_executable = detected

if not settings.chrome_user_data_dir:
    import os

    default_dir = os.path.expandvars(r"%LOCALAPPDATA%\chrome-scraper-profile")
    if not default_dir.startswith(r"%"):
        settings.chrome_user_data_dir = default_dir
    else:
        # 非 Windows 环境：使用用户主目录
        settings.chrome_user_data_dir = str(Path.home() / "chrome-scraper-profile")

# 尝试从 prompt.txt 加载已持久化的 prompt
_prompt_file = Path(__file__).parent.parent / "prompt.txt"
if _prompt_file.exists():
    try:
        saved_prompt = _prompt_file.read_text(encoding="utf-8").strip()
        if saved_prompt:
            settings.ai_analysis_prompt = saved_prompt
    except Exception:
        pass  # 加载失败时使用默认值
