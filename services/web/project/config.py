import os


basedir = os.path.abspath(os.path.dirname(__file__))


class Config(object):
    DATABASE_URL = os.getenv("DATABASE_URL")
    SECRET_KEY = os.getenv("SECRET_KEY", "dev")
    STATIC_FOLDER = f"{os.getenv('APP_FOLDER')}/project/static"
