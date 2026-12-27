from pathlib import Path


def publish_files(staged: list[Path], output_dir: Path) -> list[Path]:
    """Replace a complete report set from a private directory on the same volume."""
    published: list[tuple[Path, Path]] = []
    try:
        for source in staged:
            destination = output_dir / source.name
            backup = source.with_name(source.name + ".previous")
            if destination.exists():
                if not destination.is_file():
                    raise IsADirectoryError(destination)
                destination.replace(backup)
            published.append((destination, backup))
            source.replace(destination)
    except OSError:
        # A later destination may still be open in Word or an image viewer.
        for destination, backup in reversed(published):
            if backup.exists():
                backup.replace(destination)
            else:
                destination.unlink(missing_ok=True)
        raise
    return [path for path, _ in published]
