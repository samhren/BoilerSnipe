from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional, List


DEFAULT_INVENTORY_SUBJECTS = [
    "AAE", "AAS", "ABE", "ACCT", "AD", "AFT", "AGEC", "AGR", "AGRY", "AMST", "ANSC", "ANTH",
    "ARAB", "ARCH", "ASAM", "ASEC", "ASL", "ASM", "ASTR", "AT", "BAND", "BCHM", "BIOL",
    "BME", "BMS", "BTNY", "CAND", "CCE", "CDIS", "CE", "CEM", "CGT", "CHE", "CHM", "CHNS",
    "CIT", "CLCS", "CLPH", "CM", "CMGT", "CMPL", "CNIT", "COM", "CPB", "CS", "CSCI",
    "CSR", "DANC", "DCTC", "DSB", "EAPS", "ECE", "ECET", "ECON", "EDCI", "EDPS", "EDST", "EEE",
    "ENE", "ENGL", "ENGR", "ENGT", "ENTM", "ENTR", "EPCS", "EXPL", "FIN", "FLM", "FMGT", "FNR",
    "FR", "FS", "GEOL", "GEP", "GER", "GRAD", "GREK", "GS", "GSLA", "HDFS", "HEBR",
    "HER", "HETM", "HHS", "HIST", "HK", "HONR", "HORT", "HSCI", "HSOP", "HTM", "IBE", "IDE",
    "IDIS", "IE", "IET", "ILS", "IMPH", "INFO", "INT", "ITAL", "JPNS", "JWST", "KOR", "LA",
    "LALS", "LATN", "LC", "LING", "MA", "MATH", "MCMP", "ME", "MET", "MFET", "MGMT",
    "MIL", "MIS", "MKTG", "MSE", "MSL", "MSPE", "MUS", "NRES", "NS", "NUCL", "NUPH", "NUR", "NUTR", "OBHR",
    "OLS", "OPP", "PES", "PHIL", "PHPR", "PHRM", "PHSC", "PHST", "PHYS", "POL", "PSY", "PTGS",
    "PUBH", "QM", "REAL", "REG", "REL", "RPMP", "RUSS", "SA", "SCI", "SCLA", "SCOM", "SFS", "SLHS", "SOC", "SPAN",
    "STAT", "STRT", "SYS", "TCM", "TDM", "TECH", "THTR", "TLI", "VCS", "VIP", "VM", "WGSS"
]


class Settings(BaseSettings):
    # Database
    DATABASE_URL: str = "sqlite:///./purdue_courses.db"

    # JWT - no default, a missing SECRET_KEY must fail startup rather than
    # fall back to a value that is public in the repo
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days

    # Google OAuth - expected audience for ID tokens sent to /api/auth/google
    GOOGLE_CLIENT_ID: Optional[str] = None

    # Resend Email
    RESEND_API_KEY: Optional[str] = None

    # Proxy (optional)
    PROXY_URL: Optional[str] = None

    # Identify our automated requests instead of impersonating a browser, so
    # Purdue IT can see who is making them and contact us directly.
    USER_AGENT: str = (
        "BoilerSnipe/1.0 (+https://boilersnipe.com/about; contact@boilersnipe.com)"
    )

    # Purdue's public Banner 9 class search. Banner 8 (selfservice.mypurdue)
    # was retired on 2026-10-10.
    BANNER_BASE_URL: str = "https://apps.mypurdue.purdue.edu/StudentRegistrationSsb"

    # Scraper settings
    INVENTORY_CRON: str = "0 2 * * 0"  # Weekly on Sunday at 2 AM

    # Sniper pacing.
    #
    # The Banner 9 host sits behind an F5 BIG-IP whose rate limit is not
    # documented and has not been measured - and should not be measured with
    # bursts. The pacer starts conservatively and converges with AIMD:
    # multiplicative decrease on a block, additive increase after a clean run.
    # Rates count every HTTP request: a sweep costs a reset plus one request
    # per 500-section page for each listing (see app.sweep_plan).
    SNIPER_PACER_START_RATE: float = 0.5
    SNIPER_PACER_MIN_RATE: float = 0.2
    SNIPER_PACER_MAX_RATE: float = 0.9
    # Idle pause after a block, before the next request.
    SNIPER_PACER_RECOVERY_SECONDS: float = 15.0
    # Multiplicative decrease on a block, additive increase after a clean run.
    SNIPER_PACER_DECREASE_FACTOR: float = 0.70
    SNIPER_PACER_INCREASE_STEP: float = 0.02
    SNIPER_PACER_INCREASE_AFTER: int = 25

    # Sweeps - one bulk refresh of every tracked course - start at most this
    # often. A sweep that takes longer is followed by the next one directly;
    # with a small tracked list this is what bounds the request volume.
    SNIPER_MIN_SWEEP_SECONDS: int = 60
    # How often the worker looks for brand-new tracks, during a sweep and
    # between sweeps, so their first reading does not wait for a sweep.
    SNIPER_NEW_TRACK_POLL_SECONDS: int = 5
    # How often delisted courses are rechecked so Purdue can restore them.
    SNIPER_DELISTED_RECHECK_SECONDS: int = 3600
    # Consecutive "no such section" reads - a CRN lookup, or a complete
    # listing of its group without it - before a section is treated as
    # cancelled. One miss is not enough to tell a user their class is gone,
    # and the last one is always confirmed by a CRN lookup.
    SNIPER_SECTION_GONE_THRESHOLD: int = 3

    # Consecutive blocked/network failures before the worker stops the sweep
    # instead of firing more requests into an active block.
    SNIPER_MAX_CONSECUTIVE_FAILURES: int = 5
    # Ceiling for the exponential backoff applied after the breaker trips.
    SNIPER_BACKOFF_MAX_SECONDS: float = 300.0
    # Consecutive PARSE_FAILED results that mean Banner itself changed (as
    # Banner 8 did on 2026-10-10), not one odd row. The worker then stops
    # contacting Purdue and probes once per SNIPER_SYSTEMIC_BACKOFF_SECONDS.
    SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES: int = 10
    SNIPER_SYSTEMIC_BACKOFF_SECONDS: float = 900.0

    # Term selection. Leave CURRENT_TERM_CODE empty to pick the term
    # automatically from Banner (the newest open Fall or Spring term). Set
    # it only to override that choice; CURRENT_TERM_NAME is then its label.
    CURRENT_TERM_CODE: str = ""
    CURRENT_TERM_NAME: str = ""
    # Used only before the worker has ever resolved terms from Banner.
    FALLBACK_TERM_CODE: str = "202720"
    FALLBACK_TERM_NAME: str = "Spring 2027"
    # How often the worker re-reads Banner's term list.
    TERM_REFRESH_HOURS: float = 6.0

    # Alerting. When set, the worker emails this address once when the sniper
    # stops functioning and once when it recovers.
    ALERT_EMAIL: Optional[str] = None
    # Optional dead-man's switch (e.g. a healthchecks.io URL). The worker GETs
    # it after every healthy sweep, so a silent worker raises an alarm.
    HEALTHCHECK_PING_URL: Optional[str] = None

    INVENTORY_SUBJECTS: str = ",".join(DEFAULT_INVENTORY_SUBJECTS)
    RUN_STARTUP_INVENTORY_ONCE: bool = True
    ENABLE_RECURRING_INVENTORY: bool = False

    # CORS
    FRONTEND_URL: Optional[str] = None
    
    # Security - use "*" when behind a reverse proxy
    ALLOWED_HOSTS: str = "*"

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")

    @property
    def inventory_subject_list(self) -> List[str]:
        return [subject.strip().upper() for subject in self.INVENTORY_SUBJECTS.split(",") if subject.strip()]


settings = Settings()
