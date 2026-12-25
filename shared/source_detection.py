import os

WA_DATABASES_DIR_NAME = "Whatsapp Databases"
PRESERVED_DB_FILE_NAME = "preserved_messages.db"


def detect_source(output_root: str):
    """
    Detect source type and DB path from output_root.
    Returns (source_type, db_path) where source_type is 'android', 'ios', 'preserved_only', or None.
    """
    wa_db_dir = os.path.join(output_root, WA_DATABASES_DIR_NAME)
    for base_dir in (wa_db_dir, output_root):
        msgstore = os.path.join(base_dir, "msgstore.db")
        chat_storage = os.path.join(base_dir, "ChatStorage.sqlite")
        if os.path.isfile(msgstore):
            return ("android", msgstore)
        if os.path.isfile(chat_storage):
            return ("ios", chat_storage)
    for base_dir in (wa_db_dir, output_root):
        preserved = os.path.join(base_dir, PRESERVED_DB_FILE_NAME)
        if os.path.isfile(preserved):
            return ("preserved_only", preserved)
    return (None, None)
