from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, func, select
from sqlalchemy.orm import Session

from models import Issue, Project, UploadBatch


def overview_months(session: Session) -> list[date]:
    month = cast(func.date_trunc("month", func.timezone(
        "Asia/Ho_Chi_Minh", UploadBatch.created_at)), Date)
    return list(session.scalars(select(month).distinct().order_by(month.desc())))


def overview_data(session: Session, month: date | None = None) -> tuple:
    batches = select(UploadBatch)
    issues = select(Issue.review_status, func.count())
    project = func.coalesce(Project.ten_du_an, "Chưa gắn dự án")
    distribution = select(project, func.count()).select_from(Issue).outerjoin(
        Project, Issue.project_id == Project.id)
    if month:
        timezone = ZoneInfo("Asia/Ho_Chi_Minh")
        following = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
        batches = batches.where(
            UploadBatch.created_at >= datetime.combine(month, time.min, timezone),
            UploadBatch.created_at < datetime.combine(following, time.min, timezone),
        )
        batch_ids = batches.with_only_columns(UploadBatch.id)
        issues = issues.where(Issue.batch_id.in_(batch_ids))
        distribution = distribution.where(Issue.batch_id.in_(batch_ids))

    documents = session.scalar(select(func.count()).select_from(batches.subquery()))
    statuses = dict(session.execute(issues.group_by(Issue.review_status)).tuples().all())
    projects = session.execute(distribution.group_by(project)
                               .order_by(func.count().desc(), project)).tuples().all()
    recent = session.scalars(batches.order_by(UploadBatch.created_at.desc(), UploadBatch.id)
                             .limit(6)).all()
    return documents, statuses, projects, recent
