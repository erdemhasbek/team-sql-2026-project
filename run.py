"""Start the development server:  python run.py  (or: flask --app app run)"""
from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(debug=True)
