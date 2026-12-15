from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .main import File, Project, initialize_database, session


def find_project_id(database: Session, path: Path) -> int | None:
    resolved = path.resolve()
    matches = [project for project in database.scalars(select(Project))
               if resolved.is_relative_to(Path(project.root_path))]
    return max(matches, key=lambda project: len(Path(project.root_path).parts)).id if matches else None


def register_project(root: Path, name: str | None = None,
                     sessions: sessionmaker[Session] = session) -> int:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("A project root must be a directory")
    initialize_database(sessions.kw["bind"])
    with sessions.begin() as database:
        project = database.scalar(select(Project).where(Project.root_path == str(root)))
        if project is None:
            project = Project(root_path=str(root), name=name or root.name)
            database.add(project)
        elif name is not None:
            project.name = name
        database.flush()
        for file in database.scalars(select(File)):
            file.project_id = find_project_id(database, Path(file.path))
        return project.id
