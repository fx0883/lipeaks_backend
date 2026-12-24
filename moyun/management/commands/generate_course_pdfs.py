from django.core.management.base import BaseCommand, CommandError

from moyun.constants import PDF_VARIANTS
from moyun.models import CourseLesson
from moyun.services.course_pdf import render_course_lesson_pdf
from moyun.services.storage import promote_lesson_media_to_public, resolve_private_path
from moyun.services.tenant import get_moyun_tenant


class Command(BaseCommand):
    help = "Generate 4-variant multi-page PDF study sheets for MOYUN course lessons."

    def add_arguments(self, parser):
        parser.add_argument("--slug", type=str, default="", help="Optional single lesson slug.")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **options):
        tenant = get_moyun_tenant()
        slug = (options.get("slug") or "").strip()
        dry_run = options["dry_run"]
        force = options["force"]

        qs = CourseLesson.objects.select_related("level").filter(tenant=tenant).order_by(
            "level__sort_order", "unit_number", "lesson_order"
        )
        if slug:
            qs = qs.filter(slug=slug)
        lessons = list(qs)
        if not lessons:
            raise CommandError("No matching CourseLesson records found.")

        generated = 0
        for lesson in lessons:
            has_all = all(bool(getattr(lesson, f"pdf_{v.replace('-', '_')}_path")) for v in PDF_VARIANTS)
            if has_all and not force:
                continue
            if dry_run:
                self.stdout.write(f"[dry-run] Would generate 4 PDFs for {lesson.level.slug}/{lesson.slug}")
                generated += 4
                continue
            renderers = {}
            for variant in PDF_VARIANTS:
                rel = f"admin_staging/course_lessons/{lesson.id}/{variant}.pdf"
                abs_p = resolve_private_path(rel)
                renderers[variant] = render_course_lesson_pdf(lesson, abs_p, variant=variant)
                setattr(lesson, f"pdf_{variant.replace('-', '_')}_path", rel)
            lesson.save(
                update_fields=[
                    "pdf_hans_letter_path",
                    "pdf_hans_a4_path",
                    "pdf_hant_letter_path",
                    "pdf_hant_a4_path",
                    "updated_at",
                ]
            )
            lesson.refresh_from_db()
            if lesson.status == "published":
                promote_lesson_media_to_public(lesson)
            generated += 4
            self.stdout.write(f"[pdf]  {lesson.level.slug}/{lesson.slug} renderers={renderers}")

        self.stdout.write(self.style.SUCCESS(f"Course PDF batch finished: generated={generated} files."))
