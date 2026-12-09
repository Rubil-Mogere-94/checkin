#!/bin/bash
# Starts the FastAPI backend and the React frontend.

# Stop both services on exit
cleanup() {
    echo ""
    echo "Stopping all services..."
    [ -n "${BACKEND_PID:-}" ] && kill "$BACKEND_PID" 2>/dev/null
    [ -n "${FRONTEND_PID:-}" ] && kill "$FRONTEND_PID" 2>/dev/null
    exit
}

trap cleanup INT TERM

# 1. Backend virtual environment
if [ ! -x backend/venv/bin/python ]; then
    echo "Creating Python virtual environment..."
    python3 -m venv backend/venv
    backend/venv/bin/pip install --upgrade pip
    backend/venv/bin/pip install -r backend/requirements.txt
fi

# Port 8000 is often used by other local services; override with BACKEND_PORT.
BACKEND_PORT="${BACKEND_PORT:-8001}"

echo "Starting FastAPI backend on http://127.0.0.1:$BACKEND_PORT ..."
backend/venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port "$BACKEND_PORT" &
BACKEND_PID=$!

# 2. Frontend dependencies
if [ ! -d node_modules ]; then
    echo "Installing frontend dependencies..."
    npm install --legacy-peer-deps
fi

echo "Starting React frontend on http://localhost:3000 ..."
npm start &
FRONTEND_PID=$!

echo ""
echo "===================================================="
echo "🚀 Backend + Frontend are starting"
echo "Frontend: http://localhost:3000"
echo "Backend:  http://127.0.0.1:$BACKEND_PORT/docs"
echo "Press Ctrl+C to stop both services."
echo "===================================================="

wait
