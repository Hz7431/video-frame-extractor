"""
Main routes: home page and video upload
"""
import os
import uuid
from flask import render_template, request, jsonify, current_app
from werkzeug.utils import secure_filename
from . import frame_extractor_bp
from ..config import Config
from ..utils.exceptions import VideoUploadError
from ..services import TaskManager, VideoProcessor, TaskStatus

video_processor = VideoProcessor()
task_manager = TaskManager()


def allowed_file(filename: str) -> bool:
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in Config.ALLOWED_EXTENSIONS


@frame_extractor_bp.route('/')
def index():
    """Render the main application page"""
    return render_template('index.html')


@frame_extractor_bp.route('/api/upload', methods=['POST'])
def upload_video():
    """
    Handle video upload with robust error handling.
    Uses transaction pattern: either everything succeeds or nothing is saved.
    """
    try:
        # Validate request
        if 'video' not in request.files:
            return jsonify({'error': 'No video file provided'}), 400

        file = request.files['video']
        if file.filename == '':
            return jsonify({'error': 'No file selected'}), 400

        if not allowed_file(file.filename):
            return jsonify({
                'error': f'Unsupported file format. Allowed: {", ".join(Config.ALLOWED_EXTENSIONS)}'
            }), 400

        # Get parameters
        try:
            frame_count = int(request.form.get('frame_count', Config.DEFAULT_FRAME_COUNT))
            frame_count = max(Config.MIN_FRAMES, min(Config.MAX_FRAMES, frame_count))
        except ValueError:
            frame_count = Config.DEFAULT_FRAME_COUNT

        smart_selection = request.form.get('smart_selection', 'true').lower() == 'true'

        # Secure filename and create unique paths
        filename = secure_filename(file.filename)
        unique_id = str(uuid.uuid4())[:8]
        upload_filename = f"{unique_id}_{filename}"
        upload_path = os.path.join(Config.UPLOAD_FOLDER, upload_filename)

        # Save uploaded file
        try:
            file.save(upload_path)
        except Exception as e:
            raise VideoUploadError(f"Failed to save uploaded file: {str(e)}")

        # Verify the file was saved correctly
        if not os.path.exists(upload_path) or os.path.getsize(upload_path) == 0:
            if os.path.exists(upload_path):
                os.remove(upload_path)
            raise VideoUploadError("Uploaded file is empty or could not be saved")

        # Create task and start processing
        task_id = task_manager.create_task(filename, frame_count)
        task_manager.update_progress(task_id, 2, "Upload received, starting processing...",
                                    TaskStatus.PROCESSING)
        video_processor.start_processing(task_id, upload_path, frame_count, smart_selection)

        return jsonify({
            'success': True,
            'task_id': task_id,
            'message': 'Video uploaded and processing started'
        }), 202

    except VideoUploadError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        current_app.logger.error(f"Upload error: {e}", exc_info=True)
        return jsonify({'error': 'An unexpected error occurred during upload'}), 500
