"""复用两个平台的 Whisper 公共缓存。查找只读，下载由对应平台管理。"""
import os
from pathlib import Path
from typing import NamedTuple, Optional


MODEL_SIZES = ('tiny', 'base', 'small', 'medium', 'large', 'large-v3')
MODEL_SOURCES = ('huggingface', 'modelscope')


class CachedModel(NamedTuple):
    source: str
    path: Path


def model_files_ready(directory: Path, model_size: str) -> bool:
    """下载中断也会留下目录，必须在同一份模型内找到所需文件。"""
    def present(name):
        path = directory / name
        return path.is_file() and path.stat().st_size > 0

    required = ['model.bin', 'config.json', 'tokenizer.json']
    if model_size in ('large', 'large-v3') or directory.name.endswith('large-v3'):
        required.append('preprocessor_config.json')  # large-v3 使用 128 个频带。
    try:
        if not all(present(name) for name in required) or not (present('vocabulary.txt') or present('vocabulary.json')):
            return False
        # 仅克隆仓库而未获取大文件时，model.bin 可能只是 Git LFS 指针。
        with (directory / 'model.bin').open('rb') as weights:
            return not weights.read(64).startswith(b'version https://git-lfs.github.com/spec/')
    except OSError:
        return False  # 共享目录可能不可读或正在被其他程序清理。


def _repo_name(size):
    if size not in MODEL_SIZES:
        raise ValueError(f'不支持的模型：{size}')
    return 'faster-whisper-' + ('large-v3' if size == 'large' else size)


def _hf_snapshots(repo):
    # 其他程序可能只下载了指定提交，没有 refs/main，常规离线查询会漏掉。
    try:
        from huggingface_hub.constants import HF_HUB_CACHE
    except ImportError:
        # 独立运行环境可能尚未安装语音组件，setup 仍需识别其他软件留下的缓存。
        home = os.getenv('HF_HOME') or Path(os.getenv('XDG_CACHE_HOME') or '~/.cache') / 'huggingface'
        HF_HUB_CACHE = os.getenv('HF_HUB_CACHE') or os.getenv('HUGGINGFACE_HUB_CACHE') or Path(home) / 'hub'
    root = Path(HF_HUB_CACHE).expanduser()
    primary = root / f'models--Systran--{repo}'
    yield from sorted((primary / 'snapshots').glob('*'))
    for folder in sorted(root.glob(f'models--*--{repo}')):
        if folder != primary:
            yield from sorted((folder / 'snapshots').glob('*'))


def _modelscope_dirs(repo):
    # snapshot_download(local_files_only=True) 也可能写锁、迁移旧缓存。
    # 只读匹配 hub/models/<发布者>/<仓库> 及旧版 hub/<发布者>/<仓库>，无需安装魔搭。
    hub = Path(os.getenv('MODELSCOPE_CACHE') or '~/.cache/modelscope/hub').expanduser()
    for root in (hub / 'models', hub):
        yield root / 'Systran' / repo
        for path in sorted(root.glob(f'*/{repo}')):
            if path.parent.name != 'Systran' and not path.parent.name.startswith('.'):
                yield path


def find_cached_model(model_size: str) -> Optional[CachedModel]:
    """显式目录不回退；按名称查找时先 Hugging Face，后魔搭。"""
    if model_size not in MODEL_SIZES:
        directory = Path(model_size).expanduser()
        if not directory.is_dir() or not model_files_ready(directory, model_size):
            raise RuntimeError(f'本地模型目录不存在或不完整: {directory}')
        return CachedModel('local', directory.resolve())

    repo = _repo_name(model_size)
    try:
        from faster_whisper import download_model
        directory = Path(download_model(model_size, local_files_only=True))
    except (ImportError, OSError):
        pass  # 无转写组件时仍可在 doctor / setup 中识别已有权重。
    else:
        if model_files_ready(directory, model_size):
            return CachedModel('huggingface', directory.resolve())

    for source, candidates in [('huggingface', _hf_snapshots(repo)), ('modelscope', _modelscope_dirs(repo))]:
        for directory in candidates:
            if model_files_ready(directory, model_size):
                return CachedModel(source, directory.resolve())
    return None


def prepare_model(model_size: str, *, local_only: bool = False, source: str = 'huggingface') -> Path:
    """source 仅在两边都没有本地模型且允许下载时生效。"""
    cached = find_cached_model(model_size)
    if cached:
        return cached.path
    if local_only:
        raise RuntimeError(f'本地模型缺失或不完整: {model_size}')
    print(f'本地模型缺失或不完整，正在从 {source} 下载: {model_size}', flush=True)
    if source == 'modelscope':
        try:
            from modelscope.hub.snapshot_download import snapshot_download
        except ImportError as exc:
            raise ImportError(f'缺少魔搭下载组件，请运行 ytd setup --model {model_size} --source modelscope --yes') from exc
        directory = Path(snapshot_download('Systran/' + _repo_name(model_size)))
    elif source == 'huggingface':
        from faster_whisper import download_model
        directory = Path(download_model(model_size))
    else:
        raise ValueError(f'不支持的模型下载来源：{source}')
    if not model_files_ready(directory, model_size):
        raise RuntimeError(f'下载后模型仍不完整: {model_size}')
    return directory.resolve()
