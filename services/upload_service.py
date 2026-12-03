import re
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from models import Project, UploadBatch


class UploadError(ValueError):
    pass


def validate_pdf(name: str, content: bytes, max_size: int) -> str:
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    if "\x00" in name or not name.lower().endswith(".pdf"):
        raise UploadError("Chỉ chấp nhận tệp PDF.")
    if not content or len(content) > max_size:
        raise UploadError("Tệp rỗng hoặc vượt giới hạn dung lượng.")
    if not re.match(rb"%PDF-[12]\.\d", content):
        raise UploadError("Nội dung không có chữ ký PDF.")
    return name


def resolve_upload(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise UploadError("Đường dẫn tệp không hợp lệ.")
    return path


def upload_pdf(
    sessions: sessionmaker[Session], root: Path, max_size: int,
    project_id: UUID, actor: str, name: str, content: bytes,
) -> UploadBatch:
    original = validate_pdf(name, content, max_size)
    if not actor.strip() or "\x00" in actor:
        raise UploadError("Vui lòng nhập tên người tải lên.")
    batch_id = uuid4()
    safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(original).stem)[:95]
    relative = f"{project_id}/{batch_id}_{safe_stem}.pdf"
    path = resolve_upload(root, relative)
    written = False
    try:
        with sessions.begin() as session:
            if session.get(Project, project_id) is None:
                raise UploadError("Dự án không tồn tại.")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                written = True
                file.write(content)
            batch = UploadBatch(
                id=batch_id, project_id=project_id, original_filename=original,
                storage_path=relative, media_type="application/pdf",
                file_size_bytes=len(content), uploaded_by=actor.strip(),
            )
            session.add(batch)
        return batch
    except (OSError, SQLAlchemyError) as exc:
        if written:
            path.unlink(missing_ok=True)
        raise UploadError("Không thể lưu tệp PDF.") from exc
