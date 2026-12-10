"""回测报告模块：绩效指标、单文件离线 HTML 与 CSV 明细导出。"""

from aquant.report.html import export_csvs, generate_html_report
from aquant.report.metrics import compute_metrics

__all__ = ["compute_metrics", "export_csvs", "generate_html_report"]
