import logging
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy.orm import Session

from app.services.scraper_service import fetch_jobs
from app.services.filter_service import filter_jobs
from app.services.notification_service import notify_users
from app.services.job_identity import canonicalize_job_url
from app.database import SessionLocal
from app.models.job import Job

logger = logging.getLogger(__name__)
scheduler: BackgroundScheduler | None = None


def run_job():
    logger.info("Starting scheduled job search")

    db: Session = SessionLocal()

    try:
        jobs = fetch_jobs()

        filtered = filter_jobs(jobs)

        new_jobs = []

        for job_data in filtered:
            if not job_data.get("url"):
                continue
            job_data["url"] = canonicalize_job_url(job_data["url"])
            existing = db.query(Job).filter(Job.url == job_data["url"]).first()

            if not existing:
                job = Job(
                    title=job_data["title"],
                    company=job_data["company"],
                    location=job_data["location"],
                    url=job_data["url"],
                    date_posted=job_data.get("date_posted"),
                    salary=job_data.get("salary"),
                    tags=job_data.get("tags", []),
                )

                db.add(job)
                new_jobs.append(job_data)

        if new_jobs:
            db.commit()
            logger.info("Found %s new jobs", len(new_jobs))

            # Notificar por cada job nuevo
            for job in new_jobs:
                notify_users(job)

        else:
            logger.info("No new jobs found")

    except Exception as e:
        logger.exception("Scheduled job search failed: %s", type(e).__name__)

    finally:
        db.close()

    logger.info("Scheduled job search finished")


def start_scheduler():
    global scheduler
    if scheduler is not None and scheduler.running:
        return

    scheduler = BackgroundScheduler()
    scheduler.add_job(
        run_job,
        "interval",
        minutes=5,
        id="job-search",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    scheduler.start()
    logger.info("Job search scheduler started")


def stop_scheduler():
    if scheduler is not None and scheduler.running:
        scheduler.shutdown(wait=False)