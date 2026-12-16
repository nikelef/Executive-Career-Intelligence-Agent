from collectors.ats import ATSCollector
from collectors.base_collector import Collector
from collectors.web import WebCollector

ADAPTERS: dict[str, Collector] = {
    **{
        name: ATSCollector()
        for name in (
            "greenhouse",
            "lever",
            "ashby",
            "smartrecruiters",
            "recruitee",
            "workable",
            "workable_widget",
        )
    },
    **{
        name: WebCollector()
        for name in ("html", "rss", "news_rss", "directory", "personio", "teamtailor", "isg_greece")
    },
}
