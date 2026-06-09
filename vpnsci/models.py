"""Data models for vpnsci."""

import json
from dataclasses import asdict, dataclass, field


@dataclass
class Paper:
    """Represents a fetched academic paper."""

    doi: str = ""
    title: str = ""
    authors: list[str] = field(default_factory=list)
    journal: str = ""
    year: int | None = None
    abstract: str = ""
    full_text: str = ""
    figures: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    source: str = ""  # "webvpn" | "open_access" | "arxiv"
    pdf_path: str = ""
    url: str = ""
    # 获取状态: "ok" 拿到正文 | "metadata_only" 仅元数据 | "blocked" 被反爬/订阅墙拦截
    status: str = "ok"
    status_reason: str = ""  # 人类可读的失败原因, 供 CLI/MCP 回报给用户

    def to_json(self, indent: int = 2) -> str:
        """Serialize to JSON string."""
        return json.dumps(asdict(self), indent=indent, ensure_ascii=False)

    def to_markdown(self, include_pdf_path: bool = False) -> str:
        """Render as Markdown for Claude consumption."""
        lines = []
        lines.append(f"# {self.title or 'Untitled'}")
        lines.append("")
        if self.authors:
            lines.append(f"**Authors:** {', '.join(self.authors)}")
        if self.journal:
            lines.append(f"**Journal:** {self.journal}")
        if self.year:
            lines.append(f"**Year:** {self.year}")
        if self.doi:
            lines.append(f"**DOI:** {self.doi}")
        if self.source:
            lines.append(f"**Source:** {self.source}")
        if include_pdf_path and self.pdf_path:
            lines.append(f"**PDF saved to:** {self.pdf_path}")
        if self.status and self.status != "ok":
            lines.append(f"**Status:** {self.status}")
            if self.status_reason:
                lines.append(f"**无法获取正文原因:** {self.status_reason}")
        lines.append("")

        if self.abstract:
            lines.append("## Abstract")
            lines.append("")
            lines.append(self.abstract)
            lines.append("")

        if self.full_text:
            lines.append("## Full Text")
            lines.append("")
            lines.append(self.full_text)
            lines.append("")

        if self.figures:
            lines.append("## Figures")
            lines.append("")
            for i, fig in enumerate(self.figures, 1):
                lines.append(f"**Figure {i}:** {fig}")
            lines.append("")

        if self.references:
            lines.append("## References")
            lines.append("")
            for ref in self.references:
                lines.append(f"- {ref}")
            lines.append("")

        return "\n".join(lines)

    def to_text(self) -> str:
        """Plain text output (minimal tokens for Claude)."""
        parts = []
        if self.title:
            parts.append(self.title)
            parts.append("")
        if self.abstract:
            parts.append(self.abstract)
            parts.append("")
        if self.full_text:
            parts.append(self.full_text)
        return "\n".join(parts)

    @classmethod
    def from_json(cls, data: str | dict) -> "Paper":
        """Deserialize from JSON string or dict."""
        if isinstance(data, str):
            data = json.loads(data)
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
