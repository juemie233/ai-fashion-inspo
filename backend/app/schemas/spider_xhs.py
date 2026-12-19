"""Spider_XHS 外部采集桥接的请求/响应模型。"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

SpiderXhsMode = Literal["note", "search", "user", "likes", "collects", "comments"]


class SpiderXhsFetchRequest(BaseModel):
    """创建 Spider_XHS 采集任务。"""

    mode: SpiderXhsMode = Field(
        default="search",
        description="采集模式：note 单篇 / search 关键词 / user 博主主页 / likes 喜欢 / collects 收藏 / comments 评论",
    )
    query: str | None = Field(
        default=None,
        max_length=200,
        description="关键词（search 模式必填）",
    )
    url: str | None = Field(
        default=None,
        max_length=1000,
        description="笔记链接或博主主页链接/user_id（note/user/likes/collects/comments 必填）",
    )
    limit: int = Field(default=20, ge=1, le=200, description="最多采集多少篇笔记")
    sort_type: int = Field(
        default=0, ge=0, le=4, description="搜索排序：0 综合 1 最新 2 最多点赞 3 最多评论 4 最多收藏"
    )
    note_type: int = Field(default=0, ge=0, le=2, description="搜索类型：0 不限 1 视频 2 图文")

    @model_validator(mode="after")
    def _validate_target(self) -> "SpiderXhsFetchRequest":
        if self.query is not None:
            self.query = self.query.strip()
        if self.url is not None:
            self.url = self.url.strip()
        if self.mode == "search" and not self.query:
            raise ValueError("search 模式必须提供 query")
        if self.mode in ("note", "user", "likes", "collects", "comments") and not self.url:
            raise ValueError(f"{self.mode} 模式必须提供 url")
        return self


class SpiderXhsTaskActionRequest(BaseModel):
    """Spider_XHS 采集历史批次动作（质量审核 / 提交 AI 标签分析）。"""

    ids: list[str] | None = Field(
        default=None,
        description="可选的素材 ID 列表；省略表示整批（仍会按质量状态过滤）",
    )
