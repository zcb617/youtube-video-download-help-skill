#!/usr/bin/env python3
"""
智能 GPU 选择 Whisper 转录脚本
- 支持参数指定 GPU
- 自动检测显存，少于 4GB 则切换至最优 GPU
- 支持 .env 配置文件
- CPU 兜底
"""

import os
import sys
import argparse
import csv
import subprocess
import json
import math
from pathlib import Path
from typing import Optional, Tuple, List

if __package__:
    from .utils import AUTO_GPU, non_negative_int, user_config
    from .whisper_cache import MODEL_SIZES, MODEL_SOURCES, prepare_model
else:
    from utils import AUTO_GPU, non_negative_int, user_config
    from whisper_cache import MODEL_SIZES, MODEL_SOURCES, prepare_model

# 尝试加载 python-dotenv - 从 skill 目录的 .env 文件加载
try:
    from dotenv import load_dotenv
    script_dir = Path(__file__).parent
    skill_dir = script_dir.parent
    env_path = skill_dir / '.env'
    load_dotenv(dotenv_path=env_path)
except ImportError:
    pass


def get_gpu_info() -> List[dict]:
    """获取所有 GPU 信息"""
    try:
        # 使用 CSV 格式更可靠
        result = subprocess.run(
            ['nvidia-smi', '--query-gpu=index,name,memory.total,memory.free,uuid', '--format=csv,noheader,nounits'],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode == 0:
            gpus = []
            for row in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
                if len(row) < 4:
                    continue
                uuid = row[4].strip() if len(row) >= 5 else ''
                try:
                    gpus.append({
                        'index': int(row[0]),
                        'name': row[1],
                        'memory_total_mb': int(row[2]),
                        'memory_free_mb': int(row[3]),
                        'uuid': uuid if uuid.startswith('GPU-') else None,
                    })
                except ValueError:
                    continue  # 一张卡不提供显存数据时，不影响其他卡。
            return gpus
    except Exception as e:
        print(f"检测 GPU 失败: {e}")
    return []


def select_best_gpu(preferred_gpu: Optional[int] = None, min_memory_mb: int = 4096) -> Tuple[str, int]:
    """
    选择最优 GPU

    返回: (device, gpu_index)
    - device: 'cuda' 或 'cpu'
    - gpu_index: GPU 索引（-1 表示 CPU）
    """
    device, index, _ = select_transcription_device(preferred_gpu, min_memory_mb)
    return device, index


def resolve_device(cpu=False, gpu=None, min_memory=None):
    """只在实际转写时读取用户配置；设备和显存门槛分别覆盖。"""
    if cpu:
        return 'cpu', -1, None
    path, config = user_config()
    strict_gpu = gpu is not None
    if gpu == AUTO_GPU:
        gpu = None
    elif gpu is None:
        device = config.get('whisper', 'device', fallback=None)
        if device is None:
            device = 'cpu' if os.getenv('WHISPER_FORCE_CPU', '').lower() == 'true' else 'auto'
        device = device.lower()
        if device == 'cpu':
            return 'cpu', -1, None
        if device.startswith('gpu:') and device[4:].isdecimal():
            gpu = int(device[4:])
        elif device not in ('auto', 'gpu'):
            raise ValueError(f'{path} [whisper] device 必须是 auto、cpu、gpu 或 gpu:编号')
        strict_gpu = device != 'auto'
    if min_memory is None:
        value = config.get('whisper', 'min_memory', fallback=None)
        if value is not None:
            if not value.isdecimal():
                raise ValueError(f'{path} [whisper] min_memory 必须是非负整数（MB）')
            min_memory = int(value)
    return select_transcription_device(gpu, min_memory, strict_gpu=strict_gpu)


def select_transcription_device(preferred_gpu: Optional[int] = None,
                                min_memory_mb: Optional[int] = None, *, strict_gpu=False) -> Tuple[str, int, Optional[str]]:
    """同时返回显卡的唯一编号，避免 CUDA 与 nvidia-smi 的设备排序不同。"""
    if min_memory_mb is None:
        try:
            min_memory_mb = int(os.getenv('WHISPER_MIN_MEMORY', '4096'))
            if min_memory_mb < 0:
                raise ValueError
        except ValueError:
            raise ValueError('WHISPER_MIN_MEMORY 必须是非负整数（MB）') from None
    print(f'空闲显存最低要求：{min_memory_mb} MB')
    gpus = get_gpu_info()

    if not gpus:
        if strict_gpu:
            raise RuntimeError('配置要求使用 GPU，但未检测到可用显卡')
        print("未检测到 GPU，使用 CPU")
        return 'cpu', -1, None

    print(f"检测到 {len(gpus)} 个 GPU:")
    for gpu in gpus:
        print(f"  GPU {gpu['index']}: {gpu['name']}, "
              f"总显存: {gpu['memory_total_mb']}MB, "
              f"空闲: {gpu['memory_free_mb']}MB")

    # 如果指定了 GPU，检查其显存
    if preferred_gpu is not None:
        matching_gpu = None
        for gpu in gpus:
            if gpu['index'] == preferred_gpu:
                matching_gpu = gpu
                break

        if matching_gpu:
            free_mb = matching_gpu['memory_free_mb']
            print(f"\n指定使用 GPU {preferred_gpu}, 空闲显存: {free_mb}MB")

            if free_mb >= min_memory_mb:
                print(f"显存充足 (>= {min_memory_mb}MB)，使用 GPU {preferred_gpu}")
                return 'cuda', preferred_gpu, matching_gpu.get('uuid')
            elif strict_gpu:
                raise RuntimeError(f'GPU {preferred_gpu} 空闲显存不足：{free_mb} < {min_memory_mb} MB')
            else:
                print(f"⚠️  GPU {preferred_gpu} 显存不足 ({free_mb}MB < {min_memory_mb}MB)，切换至最优 GPU")
        elif strict_gpu:
            raise RuntimeError(f'GPU {preferred_gpu} 不存在或不可用')
        else:
            print(f"⚠️  GPU {preferred_gpu} 不存在，自动选择最优 GPU")

    # 选择显存最多的 GPU
    best_gpu = max(gpus, key=lambda g: g['memory_free_mb'])
    best_index = best_gpu['index']
    best_free = best_gpu['memory_free_mb']

    if best_free >= min_memory_mb:
        print(f"选择最优 GPU {best_index} ({best_gpu['name']}), 空闲显存: {best_free}MB")
        return 'cuda', best_index, best_gpu.get('uuid')
    elif strict_gpu:
        raise RuntimeError(f'所有 GPU 空闲显存均不足 {min_memory_mb} MB')
    else:
        print(f"⚠️  所有 GPU 显存都不足 ({best_free}MB < {min_memory_mb}MB)，使用 CPU")
        return 'cpu', -1, None


def check_and_install_whisper() -> bool:
    """检查并自动安装 faster-whisper"""
    try:
        from faster_whisper import WhisperModel
        return True
    except ImportError:
        print("⚠️  faster_whisper 未安装，尝试自动安装...")
        import subprocess
        try:
            # 尝试使用 pip3 或 pip 安装
            for pip_cmd in ['pip3', 'pip']:
                try:
                    result = subprocess.run(
                        [pip_cmd, 'install', '-q', 'faster-whisper'],
                        capture_output=True,
                        text=True,
                        timeout=120
                    )
                    if result.returncode == 0:
                        print("✅ faster-whisper 安装成功")
                        # 验证安装
                        try:
                            from faster_whisper import WhisperModel
                            print("✅ faster-whisper 验证通过")
                            return True
                        except ImportError:
                            print("⚠️  安装后验证失败")
                            return False
                    break  # pip 命令存在但安装失败，不再尝试其他 pip
                except FileNotFoundError:
                    continue  # 尝试下一个 pip 命令
            print("❌ faster-whisper 安装失败")
            print("请手动运行: pip3 install faster-whisper")
            return False
        except Exception as e:
            print(f"❌ 安装过程中出错: {e}")
            return False


def normalize_language(language: Optional[str]) -> Optional[str]:
    """auto、空字符串和 None 均表示让 Whisper 自行检测语言。"""
    if language is None or not language.strip() or language.strip().lower() == 'auto':
        return None
    return language.strip()


def vtt_time(seconds: float) -> str:
    whole, millis = divmod(round(seconds * 1000), 1000)
    minutes, second = divmod(whole, 60)
    hour, minute = divmod(minutes, 60)
    return f'{hour:02d}:{minute:02d}:{second:02d}.{millis:03d}'


def transcribe(video_path: str, output_path: str, device: str, gpu_index: int,
               model_size: str = 'large', language: Optional[str] = 'auto',
               transcript_report: Optional[str] = None, *, local_only: bool = False,
               source: str = 'huggingface', raise_errors: bool = False,
               gpu_uuid: Optional[str] = None) -> bool:
    """执行转录；机器调用的报告只在完整迭代后生成，不隐式安装组件。"""
    if gpu_index >= 0:
        # 仅给 Whisper 暴露实际选中的卡；它在 Whisper 内部的编号是 0。
        os.environ['CUDA_VISIBLE_DEVICES'] = gpu_uuid or str(gpu_index)
        print(f"\n使用 GPU {gpu_index}（CUDA_VISIBLE_DEVICES={os.environ['CUDA_VISIBLE_DEVICES']}）")

    if not local_only and transcript_report is None and not check_and_install_whisper():
        return False

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        if raise_errors:
            raise
        print("❌ faster_whisper 导入失败")
        return False

    print(f"\n加载模型: {model_size}, 设备: {device}")

    try:
        directory = prepare_model(model_size, local_only=local_only, source=source)
        model = WhisperModel(str(directory), device=device, local_files_only=True,
                             compute_type='int8' if device == 'cpu' else 'float16')

        print(f"开始转录: {video_path}")
        import time
        start = time.time()

        language = normalize_language(language)
        segments, info = model.transcribe(video_path, language=language, beam_size=5, vad_filter=True)
        detected_language = getattr(info, 'language', None)
        language_probability = getattr(info, 'language_probability', None)
        if detected_language:
            if language_probability is None:
                print(f"   检测语言: {detected_language}")
            else:
                print(f"   检测语言: {detected_language}（置信度 {language_probability:.1%}）")

        # 写入 VTT 文件；Whisper 按 30 秒补零窗口解码时末段可能越过音频总时长，须按音频时长收敛。
        duration = getattr(info, 'duration', None)
        has_duration = isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration > 0
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write('WEBVTT\n\n')
            for seg in segments:
                text = seg.text.strip()
                if not text:
                    continue
                start = max(0.0, seg.start)
                end = seg.end
                if has_duration:
                    if start >= duration:
                        continue
                    end = min(end, duration)
                if end < start:
                    continue
                f.write(f'{vtt_time(start)} --> {vtt_time(end)}\n')
                f.write(f'{text}\n\n')

        if transcript_report is not None:
            Path(transcript_report).write_text(json.dumps({
                'language': detected_language, 'durationSeconds': info.duration,
            }), encoding='utf-8')

        elapsed = time.time() - start
        print(f"\n✅ 转录完成！")
        print(f"   用时: {elapsed:.2f}秒")
        print(f"   输出: {output_path}")
        return True

    except Exception as e:
        if raise_errors:
            raise
        print(f"❌ 转录失败: {e}")
        return False


def build_parser() -> argparse.ArgumentParser:
    """构造命令行参数，供 CLI 与参数自测共用。"""
    parser = argparse.ArgumentParser(
        description='智能 GPU 选择 Whisper 转录',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python whisper_gpu.py --prepare-model              # 仅检查并下载配置的模型
  python whisper_gpu.py video.mp4                    # 自动选择最优 GPU
  python whisper_gpu.py video.mp4 --gpu 0            # 指定 GPU 0
  python whisper_gpu.py video.mp4 --model large      # 使用 large 模型
  python whisper_gpu.py video.mp4 --output sub.vtt   # 指定输出文件

环境变量 (.env):
  WHISPER_MODEL=large       # 默认模型
  WHISPER_LANGUAGE=auto     # 默认自动检测；也可指定 zh、en 等语言代码
  WHISPER_MIN_MEMORY=4096   # 最小显存要求 (MB)
        """
    )

    parser.add_argument('video', nargs='?', help='输入视频文件路径')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare-model', action='store_true', help='仅检查并下载指定模型')
    mode.add_argument('--local-only', action='store_true', help='仅使用本地模型，不下载或安装')
    parser.add_argument('--no-install', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('-o', '--output', help='输出字幕文件路径 (默认: 视频名.vtt)')
    device = parser.add_mutually_exclusive_group()
    device.add_argument('-g', '--gpu', nargs='?', const=AUTO_GPU, type=non_negative_int,
                        metavar='N', help='强制使用 GPU，省略编号时自动选卡')
    model = parser.add_mutually_exclusive_group()
    model.add_argument('-m', '--model', choices=MODEL_SIZES, help='Whisper 模型大小 (默认: large)')
    model.add_argument('--model-path', type=Path, help='只使用指定的本地模型目录')
    parser.add_argument('--source', choices=MODEL_SOURCES, default='huggingface',
                        help='准备模型时本地缺失才使用的下载源')
    parser.add_argument('-l', '--language', default=os.getenv('WHISPER_LANGUAGE', 'auto'),
                       help='识别语言 (默认: auto，自动检测；可指定 zh、en 等)')
    parser.add_argument('--min-memory', type=int,
                       help='最小显存要求 MB；默认读取 WHISPER_MIN_MEMORY，未设置用 4096')
    device.add_argument('--cpu', action='store_true', help='强制使用 CPU')
    parser.add_argument('--transcript-report', help=argparse.SUPPRESS)
    parser.add_argument('--audio-only-input', action='store_true', help=argparse.SUPPRESS)
    return parser


def is_single_audio(path, expected_duration=None):
    import av

    try:
        # 拒绝播放清单等可再次访问外部文件或网址的输入，只检查本地音频容器。
        with av.open(path, options={'protocol_whitelist': 'file',
                                    'format_whitelist': 'matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,ogg,mp3,wav'}) as container:
            if len(container.streams) != 1 or container.streams[0].type != 'audio':
                return False
            if expected_duration is not None:
                duration = container.duration
                if duration is None or not math.isfinite(duration) or duration <= 0:
                    return False
                if abs(duration / 1_000_000 - expected_duration) > min(2, max(1, expected_duration / 100)):
                    return False
            return True
    except (ValueError, OSError, av.FFmpegError):
        return False


def main():
    parser = build_parser()
    args = parser.parse_args()
    args.model = (str(args.model_path.expanduser().resolve()) if args.model_path else
                  args.model or os.getenv('WHISPER_MODEL', 'large'))

    if args.prepare_model:
        if not args.no_install and not check_and_install_whisper():
            sys.exit(1)
        try:
            prepare_model(args.model, source=args.source)
        except ImportError as exc:
            if args.no_install:
                print(f'❌ 模型依赖不可用: {exc}', file=sys.stderr)
                sys.exit(3)
            sys.exit(f'❌ 模型依赖不可用: {exc}')
        except Exception as exc:
            sys.exit(f'❌ 模型准备失败: {exc}')
        print(f'✅ 模型已就绪: {args.model}')
        return

    # 检查视频文件
    if not args.video:
        parser.error('请指定输入视频文件或使用 --prepare-model')
    if not os.path.exists(args.video):
        print(f"❌ 视频文件不存在: {args.video}")
        sys.exit(1)

    if args.audio_only_input:
        try:
            if not is_single_audio(args.video):
                sys.exit(4)
        except ImportError:
            sys.exit(3)

    # 确定输出路径
    if args.output:
        output_path = args.output
    else:
        video_name = Path(args.video).stem
        output_path = f"{video_name}.vtt"

    print(f"🎬 输入视频: {args.video}")
    print(f"📝 输出字幕: {output_path}")
    print(f"🤖 模型: {args.model}")
    language = normalize_language(args.language)
    print(f"🌐 语言: {language or 'auto（自动检测）'}")

    try:
        device, gpu_index, gpu_uuid = resolve_device(args.cpu, args.gpu, args.min_memory)
    except (ValueError, RuntimeError) as exc:
        print(f'转写设备选择失败：{exc}', file=sys.stderr)
        sys.exit(5)

    try:
        success = transcribe(args.video, output_path, device, gpu_index,
                             args.model, language, transcript_report=args.transcript_report,
                             local_only=args.local_only, source=args.source, raise_errors=args.no_install,
                             gpu_uuid=gpu_uuid)
    except ImportError as exc:
        print(f'❌ 转写依赖不可用: {exc}', file=sys.stderr)
        sys.exit(3)
    except Exception as exc:
        sys.exit(f'❌ 转录失败: {exc}')

    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()
