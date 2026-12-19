"""穿搭灵感库的 SQLAlchemy 数据模型。"""

from app.models.inspiration import (
    AIAnalysisLog,
    AIAnalysisTag,
    AIQualityReview,
    AnalysisApplyBatch,
    Inspiration,
)
from app.models.tag import Tag, InspirationTag, TagAlias
from app.models.person import (
    Blogger,
    InspirationBlogger,
    InspirationModel,
    Model,
    ModelPhoto,
    ModelPhotoSet,
    PersonGroup,
)
from app.models.face import BloggerFaceEmbedding, InspirationFaceDetection
from app.models.scraper import (
    F2AuthorSchedule,
    F2HashtagWork,
    ScraperHashtag,
    ScraperSchedule,
    ScraperTask,
    XhsAuthorSchedule,
)
from app.models.task import PendingVectorBackfill, TaskQueue
from app.models.task_run_log import TaskRunLog
from app.models.audit import AuditLog
from app.models.tag_history import TagHistory
from app.models.tag_correction import TagCorrection
from app.models.service_heartbeat import ServiceHeartbeat
from app.models.collection import Collection, CollectionItem
from app.models.folder_tag import DouyinFolderTagMap
from app.models.garment import GarmentExtractionJob, GarmentItem
from app.models.generation import GenerationRun
from app.models.pose_prompt import PosePrompt

__all__ = [
    "Inspiration",
    "AIAnalysisLog",
    "AIAnalysisTag",
    "AIQualityReview",
    "AnalysisApplyBatch",
    "Tag",
    "InspirationTag",
    "TagAlias",
    "Blogger",
    "Model",
    "InspirationBlogger",
    "InspirationModel",
    "ModelPhoto",
    "ModelPhotoSet",
    "PersonGroup",
    "BloggerFaceEmbedding",
    "InspirationFaceDetection",
    "ScraperTask",
    "ScraperSchedule",
    "F2AuthorSchedule",
    "XhsAuthorSchedule",
    "ScraperHashtag",
    "F2HashtagWork",
    "TaskQueue",
    "PendingVectorBackfill",
    "TaskRunLog",
    "AuditLog",
    "TagHistory",
    "TagCorrection",
    "ServiceHeartbeat",
    "Collection",
    "GenerationRun",
    "GarmentExtractionJob",
    "GarmentItem",
    "CollectionItem",
    "DouyinFolderTagMap",
    "PosePrompt",
]
