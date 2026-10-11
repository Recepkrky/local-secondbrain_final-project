import sqlalchemy as alchemy
from sqlalchemy.orm import Mapped, sessionmaker, mapped_column, declarative_base

engine = alchemy.create_engine("sqlite:///my_database.db", echo=True)
session = sessionmaker(bind=engine)
