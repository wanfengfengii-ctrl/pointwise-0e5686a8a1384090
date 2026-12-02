def retirement_status(db, batch_id, take_id):
    row = db.execute('''
        SELECT status FROM take_retirements WHERE batch_id = ? AND take_id = ?
    ''', (batch_id, take_id)).fetchone()
    return row['status'] if row is not None else 'active'
