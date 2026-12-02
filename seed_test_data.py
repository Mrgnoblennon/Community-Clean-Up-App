"""Add repeatable demo clean-up events without changing real events."""
import argparse
import random
import sqlite3
import secrets
import json
from werkzeug.security import generate_password_hash
from datetime import date, timedelta
from pathlib import Path

# Test locations around Australia (approximate city-centre coordinates)
LOCATIONS = [
    ('Perth', 'WA', -31.9523, 115.8613), ('Fremantle', 'WA', -32.0569, 115.7439),
    ('Bunbury', 'WA', -33.3271, 115.6414), ('Albany', 'WA', -35.0269, 117.8837),
    ('Broome', 'WA', -17.9614, 122.2359), ('Geraldton', 'WA', -28.7744, 114.6146),
    ('Sydney', 'NSW', -33.8688, 151.2093), ('Newcastle', 'NSW', -32.9283, 151.7817),
    ('Wollongong', 'NSW', -34.4278, 150.8931), ('Byron Bay', 'NSW', -28.6474, 153.6020),
    ('Melbourne', 'VIC', -37.8136, 144.9631), ('Geelong', 'VIC', -38.1499, 144.3617),
    ('Ballarat', 'VIC', -37.5622, 143.8503), ('Bendigo', 'VIC', -36.7570, 144.2794),
    ('Brisbane', 'QLD', -27.4698, 153.0251), ('Gold Coast', 'QLD', -28.0167, 153.4000),
    ('Sunshine Coast', 'QLD', -26.6500, 153.0667), ('Cairns', 'QLD', -16.9203, 145.7710),
    ('Townsville', 'QLD', -19.2589, 146.8169), ('Toowoomba', 'QLD', -27.5598, 151.9507),
    ('Adelaide', 'SA', -34.9285, 138.6007), ('Mount Gambier', 'SA', -37.8318, 140.7792),
    ('Port Lincoln', 'SA', -34.7240, 135.8580), ('Darwin', 'NT', -12.4634, 130.8456),
    ('Alice Springs', 'NT', -23.6980, 133.8807), ('Hobart', 'TAS', -42.8821, 147.3272),
    ('Launceston', 'TAS', -41.4332, 147.1441), ('Devonport', 'TAS', -41.1767, 146.3515),
    ('Canberra', 'ACT', -35.2809, 149.1300), ('Queanbeyan', 'NSW', -35.3533, 149.2342),
]
ACTIVITIES = [
    ('Park Litter Pick', 'Help collect litter in public parkland.', 'Gloves, bags and closed shoes'),
    ('Riverbank Clean-Up', 'Remove rubbish from local waterways and riverbanks.', 'Gloves, bags and sturdy shoes'),
    ('Community Street Clean-Up', 'Collect litter from community streets and shared spaces.', 'Gloves, bags and high-visibility vest'),
    ('Coastal Clean-Up', 'Help remove litter from coastal public areas.', 'Gloves, bags and sun protection'),
    ('Bushland Care Day', 'Remove rubbish from bushland trails and public reserves.', 'Gloves, bags and sturdy shoes'),
]



# Internal tracking means event titles don't need a visible test-data label.
def setup_tracking(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS seeded_events (
        seed_key TEXT PRIMARY KEY,
        event_id INTEGER NOT NULL UNIQUE
    )''')


def old_seed_number(name):
    import re
    match = re.match(r'^\[DEMO AU\s+(\d+)\]\s*', name)
    return int(match.group(1)) if match else None


def clean_title(name):
    import re
    return re.sub(r'^\[DEMO(?: AU(?:\s+\d+)?)?\]\s*', '', name).strip()


def migrate_old_names(connection):
    # Rename only recognisable old seeded records, preserving manual titles.
    renamed = 0
    for event_id, name in connection.execute('SELECT id, name FROM events').fetchall():
        if not (name.startswith('[DEMO AU') or name.startswith('[DEMO]')):
            continue
        new_name = clean_title(name)
        if not new_name or new_name == name:
            continue
        connection.execute('UPDATE events SET name = ? WHERE id = ?', (new_name, event_id))
        index = old_seed_number(name)
        if index is not None:
            connection.execute('INSERT OR IGNORE INTO seeded_events(seed_key,event_id) VALUES (?,?)',
                               (f'au-{index:04d}', event_id))
        renamed += 1
    return renamed


def has_real_bookings(connection, event_id):
    cols = {row[1] for row in connection.execute('PRAGMA table_info(registrations)')}
    rows = connection.execute('SELECT * FROM registrations WHERE event_id=?', (event_id,)).fetchall()
    names = [row[1] for row in connection.execute('PRAGMA table_info(registrations)')]
    for row in rows:
        reg = dict(zip(names, row))
        email = str(reg.get('email') or '')
        if not (email.startswith('demo-au-') and email.endswith('@example.invalid')):
            return True
        if any(reg.get(field) is not None for field in ('user_id','participant_id') if field in cols):
            return True
    return False


def reduce_generated(connection, count):
    # Only delete entries explicitly tracked as generated, never manual events.
    removed = protected = 0
    for key, event_id in connection.execute('SELECT seed_key,event_id FROM seeded_events').fetchall():
        if not key.startswith('au-') or int(key[3:]) <= count:
            continue
        if has_real_bookings(connection, event_id):
            protected += 1
            continue
        connection.execute('DELETE FROM registrations WHERE event_id=?', (event_id,))
        connection.execute('DELETE FROM events WHERE id=?', (event_id,))
        connection.execute('DELETE FROM seeded_events WHERE seed_key=?', (key,))
        removed += 1
    return removed, protected


def seed(count, database, reduce=False):
    if not database.is_file():
        raise SystemExit('Database not found. Run python3 database.py first.')
    rng = random.Random(20261119)
    today = date.today()
    with sqlite3.connect(database) as connection:
        connection.execute('PRAGMA foreign_keys=ON')
        required = {'name','location','latitude','longitude','date','time','registered',
                    'capacity','description','equipment','safety_instructions'}
        columns = {row[1] for row in connection.execute('PRAGMA table_info(events)')}
        if not required.issubset(columns):
            raise SystemExit('Missing event columns. Run python3 database.py first.')
        setup_tracking(connection)
        # Every generated event belongs to the approved sample organiser.
        organiser = connection.execute("SELECT id FROM users WHERE email=? AND role='organiser' AND approved=1", ('demo.organiser@example.invalid',)).fetchone()
        if not organiser:
            raise SystemExit('Run python3 seed_test_data.py --accounts-only first to create the organiser account.')
        organiser_id = organiser[0]
        # Register old numbered seed rows BEFORE renaming so --reduce works.
        for event_id, name in connection.execute('SELECT id,name FROM events').fetchall():
            n = old_seed_number(name)
            if n is not None:
                connection.execute('INSERT OR IGNORE INTO seeded_events(seed_key,event_id) VALUES (?,?)',
                                   (f'au-{n:04d}',event_id))
        removed, protected = reduce_generated(connection,count) if reduce else (0,0)
        renamed = migrate_old_names(connection)
        created = skipped = full_count = 0
        for index in range(1,count+1):
            city,state,lat,lon = LOCATIONS[(index-1)%len(LOCATIONS)]
            activity,description,equipment = ACTIVITIES[(index-1)%len(ACTIVITIES)]
            title = f'{city} {activity}'
            key = f'au-{index:04d}'
            # Keep any existing seeded row; don't recreate it after renaming.
            if connection.execute('SELECT 1 FROM seeded_events WHERE seed_key=?',(key,)).fetchone():
                skipped += 1
                continue
            # Older unnumbered seed events may already have this title.
            if connection.execute('SELECT 1 FROM events WHERE name=?',(title,)).fetchone():
                skipped += 1
                continue
            offset = rng.randint(-75,-1) if index%5==0 else rng.randint(2,120)
            event_date = (today+timedelta(days=offset)).isoformat()
            start_hour = rng.choice([7,8,9,10,13,15])
            event_time = f'{start_hour:02d}:00-{start_hour+2:02d}:00'
            capacity = rng.choice([10,15,20,25,30,40])
            full = index%7==0
            cursor = connection.execute('''INSERT INTO events
                (name,location,latitude,longitude,date,time,registered,capacity,
                 description,equipment,safety_instructions,organiser_id)
                 VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                (title,f'{city}, {state}, Australia',lat,lon,event_date,event_time,
                 capacity if full else 0,capacity,description,equipment,
                 'Follow organiser instructions, wear enclosed shoes, and avoid hazardous items.',organiser_id))
            event_id=cursor.lastrowid
            connection.execute('INSERT INTO seeded_events(seed_key,event_id) VALUES (?,?)',(key,event_id))
            if full:
                portions=[capacity//3,capacity//3,capacity-2*(capacity//3)]
                for booking_number,attendees in enumerate(portions,1):
                    connection.execute('''INSERT INTO registrations
                        (event_id,name,email,attendee_count) VALUES (?,?,?,?)''',
                        (event_id,f'Guest {booking_number}',
                         f'demo-au-{index:03d}-{booking_number}@example.invalid',attendees))
                full_count+=1
            created+=1
    print(f'Created {created} events; {skipped} already existed; renamed {renamed} older event titles.')
    print(f'Created {full_count} fully booked events.')
    if reduce:
        print(f'Removed {removed} excess tracked events; protected {protected} with real bookings.')
    print('Generated events are tracked internally in SQLite, not labelled on the website.')

def seed_accounts(database):
    # Password is random and only stored locally, never in the downloadable ZIP.
    credential_path = database.parent / 'demo_credentials.json'
    if credential_path.exists():
        credentials = json.loads(credential_path.read_text())
    else:
        credentials = {'password': secrets.token_urlsafe(16)}
        credential_path.write_text(json.dumps(credentials, indent=2))
        try:
            credential_path.chmod(0o600)
        except OSError:
            pass

    accounts = [
        ('Alex Morgan', 'demo.admin@example.invalid', 'organiser', 1, 1),
        ('Jamie Wilson', 'demo.organiser@example.invalid', 'organiser', 1, 0),
        ('Taylor Reed', 'demo.pending@example.invalid', 'organiser', 0, 0),
        ('Chase Barrett-Brown', 'cbb@gmail.com', 'participant', 1, 0),
        ('Jordan Lee', 'demo.new@example.invalid', 'participant', 1, 0),
        ('Sam Parker', 'demo.second@example.invalid', 'organiser', 1, 0),
    ]
    created = 0
    with sqlite3.connect(database) as connection:
        columns = {row[1] for row in connection.execute('PRAGMA table_info(users)')}
        if 'is_admin' not in columns:
            raise SystemExit('Run python database.py first (missing admin column).')
        for name, email, role, approved, is_admin in accounts:
            exists = connection.execute('SELECT id FROM users WHERE email=?', (email,)).fetchone()
            if exists:
                continue
            connection.execute('''INSERT INTO users (name,email,password_hash,role,approved,is_admin)
                VALUES (?,?,?,?,?,?)''', (name, email,
                generate_password_hash(credentials['password']), role, approved, is_admin))
            created += 1
    print(f'Created {created} demo accounts (existing accounts unchanged).')
    print('Demo login emails:')
    for _, email, role, approved, is_admin in accounts:
        print(f'  {email} — {"admin" if is_admin else role + (" (pending)" if not approved else "")}')
    print(f'Password for demo accounts: {credentials["password"]}')
    print(f'Credentials saved locally to: {credential_path}')


def seed_showcase(database):
    # Reuse application migrations without starting the web server.
    import os
    os.chdir(database.parent.parent)
    os.environ.setdefault('FLASK_SECRET_KEY', secrets.token_urlsafe(32))
    import app
    from rewards import record_attendance_points, reconcile_monthly_bonus
    password = json.loads((database.parent / 'demo_credentials.json').read_text())['password']
    today = date.today()
    with sqlite3.connect(database) as c:
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('CREATE TABLE IF NOT EXISTS showcase_seed (key TEXT PRIMARY KEY)')
        if c.execute("SELECT 1 FROM showcase_seed WHERE key='v1'").fetchone():
            print('Showcase already seeded; existing activity preserved.')
            return
        def user(email):
            return c.execute('SELECT id FROM users WHERE email=?', (email,)).fetchone()[0]
        participant = user('cbb@gmail.com')
        newcomer = user('demo.new@example.invalid')
        owner = user('demo.organiser@example.invalid')
        second = user('demo.second@example.invalid')
        def event(key, title, location, lat, lng, day, capacity=20, organiser=owner, cancelled=0):
            eid = c.execute("""INSERT INTO events(name,location,latitude,longitude,date,time,registered,capacity,
                description,equipment,safety_instructions,organiser_id,cancelled,cancellation_reason)
                VALUES(?,?,?,?,?,'09:00-11:00',0,?,?,?,?,?,?,?)""",
                (title,location,lat,lng,day.isoformat(),capacity,'Collect litter and care for shared public spaces.',
                 'Gloves, bags and enclosed shoes','Follow organiser instructions.',organiser,cancelled,
                 'Unsafe weather conditions' if cancelled else None)).lastrowid
            c.execute('INSERT INTO seeded_events VALUES (?,?)', ('showcase-'+key,eid))
            return eid
        def booking(eid, uid, name, email, attended=0, count=1):
            rid = c.execute("""INSERT INTO registrations(event_id,user_id,name,email,attendee_count,attended,
                attendance_marked_at,attendance_marked_by,phone) VALUES(?,?,?,?,?,?,?,?,?)""",
                (eid,uid,name,email,count,attended,today.isoformat()+' 12:00:00' if attended else None,
                 owner if attended else None,'0400000000')).lastrowid
            c.execute('UPDATE events SET registered=registered+? WHERE id=?',(count,eid))
            return rid
        # Three confirmed events in the previous calendar month earn 450 points.
        previous = today.replace(day=1)-timedelta(days=1)
        sites = [('South Beach','Fremantle',-32.073,115.751),('Leighton Beach','North Fremantle',-32.029,115.750),
                 ('Point Walter','Bicton',-32.011,115.788)]
        for i,(title,location,lat,lng) in enumerate(sites):
            day = previous.replace(day=5+i*7)
            eid = event('history-'+str(i),title+' Volunteer Day',location,lat,lng,day)
            rid = booking(eid,participant,'Chase Barrett-Brown','cbb@gmail.com',1)
            record_attendance_points(c,participant,rid,True)
            reconcile_monthly_bonus(c,participant,day.isoformat()[:7])
        upcoming = event('upcoming','Port Beach Community Clean-Up','North Fremantle',-32.039,115.748,today+timedelta(days=7))
        booking(upcoming,participant,'Chase Barrett-Brown','cbb@gmail.com')
        booking(upcoming,newcomer,'Jordan Lee','demo.new@example.invalid')
        event('other','Hyde Park Volunteer Day','Perth',-31.938,115.863,today+timedelta(days=10),organiser=second)
        cancelled = event('cancelled','Coogee Coastal Care','Coogee',-32.115,115.762,today+timedelta(days=5),cancelled=1)
        booking(cancelled,newcomer,'Jordan Lee','demo.new@example.invalid')
        c.execute('INSERT INTO cancellation_notifications VALUES (?,?,?)',(cancelled,'demo.new@example.invalid','Unsafe weather conditions'))
        full = event('full','Cottesloe Community Day','Cottesloe',-31.994,115.751,today+timedelta(days=8),capacity=5)
        booking(full,None,'Casey Smith','demo-showcase-guest@example.invalid',count=5)
        event('cancel-next','Bathers Beach Volunteer Day','Fremantle',-32.057,115.744,today+timedelta(days=12))
        for name,email,approved in [('Coastal Coffee Co.','demo.coffee@example.invalid',1),('Green Living Store','demo.eco@example.invalid',1),('Neighbourhood Bakery','demo.bakery@example.invalid',0)]:
            cur = c.execute('INSERT OR IGNORE INTO businesses(name,email,password_hash,approved) VALUES(?,?,?,?)',
                (name,email,generate_password_hash(password),approved))
            if cur.rowcount and approved:
                gifts = [('Free Coffee','Enjoy a complimentary coffee of your choice.',50,12),('Cafe Lunch Voucher','Enjoy lunch at our local café.',150,5)] if 'coffee' in email else [('Reusable Tote Bag','A reusable tote for everyday shopping.',100,8),('Reusable Water Bottle','A reusable water bottle for your next clean-up.',250,4),('Eco Starter Kit','Everyday essentials for a more sustainable lifestyle.',600,3),('Bamboo Cutlery Set','Currently out of stock',80,0)]
                for title,description,cost,stock in gifts:
                    c.execute('INSERT INTO rewards(business_id,title,description,cost,stock) VALUES(?,?,?,?,?)',(cur.lastrowid,title,description,cost,stock))
        for lat,lng,description in [(-32.056,115.744,'Plastic wrappers near the foreshore.'),(-32.029,115.750,'Discarded bottles near the beach path.'),(-31.938,115.863,'Litter around the picnic area.')]:
            c.execute('INSERT INTO litter_reports(user_id,latitude,longitude,description) VALUES(?,?,?,?)',(participant,lat,lng,description))
        for i,(amount,name) in enumerate([(2500,'Community Supporter'),(5000,'Anonymous'),(1000,'Local Volunteer')]):
            c.execute('INSERT OR IGNORE INTO donations(amount_cents,donor_name,submission_token) VALUES(?,?,?)',(amount,name,'showcase-demo-'+str(i)))
        c.execute("INSERT INTO showcase_seed VALUES ('v1')")
    print('Showcase seeded: 450 initial points, six rewards, three businesses, local events, litter reports and $85 simulated donations.')
    print('Business logins: demo.coffee@example.invalid, demo.eco@example.invalid, demo.bakery@example.invalid (same demo password).')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Add Australian clean-up events for testing')
    parser.add_argument('--count',type=int,default=30,help='Number of generated events (default 30)')
    parser.add_argument('--reduce-demo',action='store_true',help='Remove excess tracked generated events without real bookings')
    parser.add_argument('--accounts-only',action='store_true',help='Create sample accounts without adding events')
    args=parser.parse_args()
    if not 1 <= args.count <= 2000:
        parser.error('--count must be between 1 and 2000')
    database=Path(__file__).resolve().parent/'instance'/'cleanup.db'
    seed_accounts(database)
    if not args.accounts_only:
        seed(args.count,database,reduce=args.reduce_demo)
        seed_showcase(database)
