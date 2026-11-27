"""Read only imitation credentials; never evaluate or print credential text."""
import ast
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
PAPER_REST = 'https://openapivts.koreainvestment.com:29443'
PAPER_WS = 'ws://ops.koreainvestment.com:31000'
VERSIONS = {f'S1-v0.{n}': n for n in range(2, 7)}


class ConfigError(ValueError):
    pass


def dictionary_file(path: Path) -> dict:
    try:
        text = path.read_text(encoding='utf-8-sig')
    except OSError:
        raise ConfigError('설정 파일을 읽을 수 없습니다.') from None
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        try:
            parsed = ast.literal_eval(text)
        except (SyntaxError, ValueError, TypeError, RecursionError):
            # The supplied file uses unquoted key:value lines inside braces.
            parsed = {}
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped in ('{', '}') or stripped.startswith('#'): continue
                match = re.fullmatch(r'''\s*['"]?([A-Za-z_가-힣][A-Za-z0-9_가-힣 ]*)['"]?\s*:\s*(.*?)\s*,?\s*''', line)
                if not match:
                    # Ignore human section labels; only explicitly named imitation fields are used.
                    continue
                key, value = match.groups()
                key=key.strip()
                value = value.strip().rstrip(',').strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'": value = value[1:-1]
                if key in parsed: raise ConfigError('설정에 중복된 항목이 있습니다.') from None
                parsed[key] = value
    if not isinstance(parsed, dict): raise ConfigError('설정은 딕셔너리여야 합니다.') from None
    return parsed


@dataclass(repr=False, frozen=True)
class PaperCredentials:
    appkey: str = field(repr=False)
    appsecret: str = field(repr=False)
    cano: str = field(default='', repr=False)
    htsid: str = field(default='', repr=False)
    product: str = '03'

    @classmethod
    def load(cls, path: Path):
        raw = dictionary_file(path)
        def value(key): return str(raw.get(key, '')).strip()
        if not value('imitation_appkey') or not value('imitation_appsecret'):
            raise ConfigError('imitation_appkey와 imitation_appsecret이 필요합니다.')
        cano = re.sub(r'[-\s]', '', value('imitation_cano') or value('모의투자계좌'))
        htsid = value('imitation_htsid') or value('ID')
        product = value('imitation_product') or '03'
        if re.fullmatch(r'\d{10}',cano):cano,product=cano[:8],cano[8:]
        if cano and not re.fullmatch(r'\d{8}', cano): raise ConfigError('imitation_cano는 모의 계좌 앞 8자리여야 합니다.')
        if product != '03': raise ConfigError('모의 국내 선물옵션 상품코드 03만 허용합니다.')
        return cls(value('imitation_appkey'), value('imitation_appsecret'), cano, htsid, product)

    def __repr__(self): return 'PaperCredentials(<redacted>)'


@dataclass(frozen=True)
class PaperSettings:
    credentials_path: Path = BACKEND/'rowdata/gijeongcho_api.text'
    runtime: Path = BACKEND/'runtime/paper'
    strategy: str = 'S1-v0.2'
    autostart: bool = True
    daily_budget: int = 5_000_000
    audit_seconds: float = 10.0
    stream_idle_seconds: float = 30.0

    @classmethod
    def from_env(cls):
        strategy = os.getenv('KIS_PAPER_STRATEGY', 'S1-v0.2')
        if strategy not in VERSIONS: raise ConfigError('모의 전략은 S1-v0.2~v0.6 중 선택하세요.')
        runtime = Path(os.getenv('KIS_PAPER_RUNTIME', str(BACKEND/'runtime/paper')))
        try: audit = float(os.getenv('KIS_PAPER_AUDIT_SECONDS', '10'))
        except ValueError: raise ConfigError('KIS_PAPER_AUDIT_SECONDS는 초 단위 숫자여야 합니다.') from None
        if not 2 <= audit <= 600: raise ConfigError('KIS_PAPER_AUDIT_SECONDS는 2~600초 사이여야 합니다.')
        try: idle = float(os.getenv('KIS_PAPER_STREAM_IDLE_SECONDS', '30'))
        except ValueError: raise ConfigError('KIS_PAPER_STREAM_IDLE_SECONDS는 초 단위 숫자여야 합니다.') from None
        if not 10 <= idle <= 600: raise ConfigError('KIS_PAPER_STREAM_IDLE_SECONDS는 10~600초 사이여야 합니다.')
        return cls(credentials_path=Path(os.getenv('KIS_PAPER_CREDENTIALS', str(BACKEND/'rowdata/gijeongcho_api.text'))),
                   runtime=runtime,
                   strategy=strategy, autostart=os.getenv('KIS_PAPER_AUTOSTART', 'true').lower() in ('true','1','yes'),
                   audit_seconds=audit, stream_idle_seconds=idle)
