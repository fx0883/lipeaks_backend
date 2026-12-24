from moyun.services.work_pdf import render_work_pdf


def render_sample_pack_pdf(work, output_abs_path: str) -> None:
    render_work_pdf(work, output_abs_path, variant="hans-a4", sample_pack_footer=True)
