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
import subprocess
import json
from pathlib import Path
from typing import Optional, Tuple, List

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
            ['nvidia-smi', '--query-gpu=index,name,memory.total,memory.free', '--format=csv,noheader,nounits'],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode == 0:
            gpus = []
            for line in result.stdout.strip().split('\n'):
                if line.strip():
                    parts = line.split(', ')
                    if len(parts) >= 4:
                        gpus.append({
                            'index': int(parts[0]),
                            'name': parts[1],
                            'memory_total_mb': int(parts[2]),
                            'memory_free_mb': int(parts[3])
                        })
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
    gpus = get_gpu_info()

    if not gpus:
        print("未检测到 GPU，使用 CPU")
        return 'cpu', -1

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
                return 'cuda', preferred_gpu
            else:
                print(f"⚠️  GPU {preferred_gpu} 显存不足 ({free_mb}MB < {min_memory_mb}MB)，切换至最优 GPU")
        else:
            print(f"⚠️  GPU {preferred_gpu} 不存在，自动选择最优 GPU")

    # 选择显存最多的 GPU
    best_gpu = max(gpus, key=lambda g: g['memory_free_mb'])
    best_index = best_gpu['index']
    best_free = best_gpu['memory_free_mb']

    if best_free >= min_memory_mb:
        print(f"选择最优 GPU {best_index} ({best_gpu['name']}), 空闲显存: {best_free}MB")
        return 'cuda', best_index
    else:
        print(f"⚠️  所有 GPU 显存都不足 ({best_free}MB < {min_memory_mb}MB)，使用 CPU")
        return 'cpu', -1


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


def model_files_ready(directory: Path, model_size: str) -> bool:
    """首次下载中断也会留下缓存目录，不能只检查目录是否存在。"""
    def present(name):
        path = directory / name
        return path.is_file() and path.stat().st_size > 0

    required = ['model.bin', 'config.json', 'tokenizer.json']
    if model_size in ('large', 'large-v3'):
        required.append('preprocessor_config.json')  # large-v3 使用 128 个频带。
    return all(present(name) for name in required) and (present('vocabulary.txt') or present('vocabulary.json'))


def prepare_model(model_size: str, *, local_only: bool = False) -> Path:
    """优先离线检查指定模型；计时转写阶段绝不补下载。"""
    from faster_whisper import download_model

    if Path(model_size).is_dir():
        directory = Path(model_size)
    else:
        try:
            directory = Path(download_model(model_size, local_files_only=True))
        except FileNotFoundError:
            directory = None
        if directory is not None and model_files_ready(directory, model_size):
            return directory
        if local_only:
            raise RuntimeError(f'本地模型缺失或不完整: {model_size}')
        print(f'本地模型缺失或不完整，正在下载: {model_size}', flush=True)
        directory = Path(download_model(model_size))
    if not model_files_ready(directory, model_size):
        raise RuntimeError(f'本地模型缺失或不完整: {model_size}')
    return directory


def normalize_language(language: Optional[str]) -> Optional[str]:
    """auto、空字符串和 None 均表示让 Whisper 自行检测语言。"""
    if language is None or not language.strip() or language.strip().lower() == 'auto':
        return None
    return language.strip()


def transcribe(video_path: str, output_path: str, device: str, gpu_index: int,
               model_size: str = 'large', language: Optional[str] = 'auto',
               transcript_report: Optional[str] = None, *, local_only: bool = False) -> bool:
    """执行转录；机器调用的报告只在完整迭代后生成，不隐式安装组件。"""
    if not local_only and transcript_report is None and not check_and_install_whisper():
        return False

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("❌ faster_whisper 导入失败")
        return False

    # 设置 GPU 环境变量
    if gpu_index >= 0:
        os.environ['CUDA_VISIBLE_DEVICES'] = str(gpu_index)
        print(f"\n设置 CUDA_VISIBLE_DEVICES={gpu_index}")

    print(f"\n加载模型: {model_size}, 设备: {device}")

    try:
        directory = prepare_model(model_size, local_only=local_only)
        model = WhisperModel(str(directory), device=device, local_files_only=True,
                             compute_type='int8' if device == 'cpu' else 'float16')

        print(f"开始转录: {video_path}")
        import time
        start = time.time()

        language = normalize_language(language)
        segments, info = model.transcribe(video_path, language=language, beam_size=5)
        detected_language = getattr(info, 'language', None)
        language_probability = getattr(info, 'language_probability', None)
        if detected_language:
            if language_probability is None:
                print(f"   检测语言: {detected_language}")
            else:
                print(f"   检测语言: {detected_language}（置信度 {language_probability:.1%}）")

        # 写入 VTT 文件
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write('WEBVTT\n\n')
            for seg in segments:
                s_h = int(seg.start // 3600)
                s_m = int((seg.start % 3600) // 60)
                s_s = seg.start % 60
                e_h = int(seg.end // 3600)
                e_m = int((seg.end % 3600) // 60)
                e_s = seg.end % 60
                f.write(f'{s_h:02d}:{s_m:02d}:{s_s:06.3f} --> {e_h:02d}:{e_m:02d}:{e_s:06.3f}\n')
                f.write(f'{seg.text.strip()}\n\n')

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
    parser.add_argument('-g', '--gpu', type=int, help='指定 GPU 索引 (如: 0, 1)')
    parser.add_argument('-m', '--model', default=os.getenv('WHISPER_MODEL', 'large'),
                       choices=['tiny', 'base', 'small', 'medium', 'large', 'large-v3'],
                       help='Whisper 模型大小 (默认: large)')
    parser.add_argument('-l', '--language', default=os.getenv('WHISPER_LANGUAGE', 'auto'),
                       help='识别语言 (默认: auto，自动检测；可指定 zh、en 等)')
    parser.add_argument('--min-memory', type=int,
                       default=int(os.getenv('WHISPER_MIN_MEMORY', '4096')),
                       help='最小显存要求 MB，不足则切换 GPU (默认: 4096)')
    parser.add_argument('--cpu', action='store_true', help='强制使用 CPU')
    parser.add_argument('--transcript-report', help=argparse.SUPPRESS)
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.prepare_model:
        if not args.no_install and not check_and_install_whisper():
            sys.exit(1)
        try:
            prepare_model(args.model)
        except ImportError:
            sys.exit('❌ faster_whisper 导入失败')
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
    print(f"💾 最小显存要求: {args.min_memory}MB\n")

    # 选择设备
    if args.cpu:
        device, gpu_index = 'cpu', -1
        print("强制使用 CPU")
    else:
        device, gpu_index = select_best_gpu(args.gpu, args.min_memory)

    # 执行转录
    success = transcribe(args.video, output_path, device, gpu_index,
                        args.model, language, transcript_report=args.transcript_report,
                        local_only=args.local_only)

    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()
