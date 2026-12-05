import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    stand_url: str
    jev_url: str
    jev_key: str = field(repr=False)
    deepseek_url: str
    deepseek_key: str = field(repr=False)
    threshold: float = 0.85
    jev_model: str = "jev-latest"
    deepseek_model: str = "deepseek-flash"

    @classmethod
    def from_env(cls):
        threshold = float(os.getenv("JEV_SAFE_THRESHOLD", "0.85"))
        if not 0 < threshold <= 1:
            raise ValueError("JEV_SAFE_THRESHOLD должен быть больше 0 и не больше 1")
        return cls(
            stand_url=os.getenv("STAND_URL", "").rstrip("/"),
            jev_url=os.getenv("JEV_BASE_URL", "").rstrip("/"),
            jev_key=os.getenv("JEV_API_KEY", ""),
            deepseek_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/"),
            deepseek_key=os.getenv("DEEPSEEK_API_KEY", ""),
            threshold=threshold,
            jev_model=os.getenv("JEV_MODEL", "jev-latest"),
            deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
        )
