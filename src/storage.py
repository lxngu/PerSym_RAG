import time

import aiosqlite
import asyncio
import json
import sqlite3

class DataStorage:
    def __init__(self, db_name, config_file):
        self.db_name = db_name
        self.lock = None
        self.config_file = config_file
        self.columns = {}

    async def get_lock(self):
        if self.lock is None:
            self.lock = asyncio.Lock()
        return self.lock

    async def create_tables_from_config(self):
        with open(self.config_file, 'r') as f:
            config = json.load(f)
        async with aiosqlite.connect(self.db_name) as db:
            for table in config['tables']:
                columns = []
                m_columns = []
                for column in table['columns']:
                    column_definition = f"{column['name']} {column['type']}"
                    m_columns.append(column['name'])
                    if column.get('primary_key'):
                        column_definition += " PRIMARY KEY"
                    if column.get('not_null'):
                        column_definition += " NOT NULL"
                    columns.append(column_definition)
                self.columns[table['name']] = m_columns
                create_table_sql = f"CREATE TABLE IF NOT EXISTS {table['name']} ({', '.join(columns)})"
                print(columns)
                await db.execute(create_table_sql)
                await db.commit()

    async def initialize_db(self):
        async with aiosqlite.connect(self.db_name) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.commit()

    async def upsert(self, table, data):
        lock = await self.get_lock()
        for i in range(3):
            try:
                async with lock:
                    async with aiosqlite.connect(self.db_name, timeout=30) as db:
                        keys = []
                        values = []
                        for key, value in data.items():
                            keys.append(key)
                            values.append(value)
                        sql_keys = ', '.join(data.keys())
                        fill_for_values = ', '.join('?' for _ in data)
                        sql = f'''INSERT OR REPLACE INTO {table} ({sql_keys}) VALUES ({fill_for_values})'''
                        await db.execute("PRAGMA journal_mode=WAL")
                        await db.execute(sql, tuple(data.values()),)
                        await db.commit()
                return
            except sqlite3.OperationalError as e:
                print(e)
                time.sleep(1)

    async def upsert_all(self,table,datas):
        lock = await self.get_lock()
        for i in range(3):
            try:
                async with lock:
                    async with aiosqlite.connect(self.db_name, timeout=30) as db:
                        keys = []
                        values = []
                        for data in datas:
                            if keys == []:
                                keys = data.keys()
                            values.append(tuple(data.values()))
                        sql_keys = ', '.join(keys)
                        fill_for_values = ', '.join('?' for _ in keys)
                        sql = f'INSERT OR REPLACE INTO {table} ({sql_keys}) VALUES ({fill_for_values})'
                        await db.execute("PRAGMA journal_mode=WAL")
                        await db.executemany(sql, values)
                        await db.commit()
                return
            except sqlite3.OperationalError as e:
                print(e)
                time.sleep(1)


    async def get(self, table, key_value):
        result = None
        lock = await self.get_lock()
        async with lock:
            async with aiosqlite.connect(self.db_name, timeout=30) as db:
                await db.execute("PRAGMA journal_mode=WAL;")
                key = key_value[0]
                value = key_value[1]

                query_sql = f"SELECT * FROM {table} WHERE {key} = ?"

                async with db.execute(query_sql, (value,)) as cursor:
                    result = await cursor.fetchone()
                await db.commit()
                if result == None:
                    return None
        return dict(zip(self.columns[table], result))

    async def query(self, table, key_value, query_key=['*']):
        lock = await self.get_lock()
        async with lock:
            async with aiosqlite.connect(self.db_name) as db:
                key = key_value[0]
                value = key_value[1]
                query = ','.join(query_key)
                async with db.execute(f'''SELECT {query} FROM {table} WHERE {key} = ?''',(value,)) as cursor:
                    datas =  await cursor.fetchall()
                    results = []
                    columns= self.columns[table]
                    if query_key != ['*']:
                        columns = query_key
                    for data in datas:
                        results.append(dict(zip(columns, data)))
                    return results

    async def all(self,table):
        lock = await self.get_lock()
        async with lock:
            async with aiosqlite.connect(self.db_name) as db:
                async with db.execute(f'''SELECT * FROM {table}''') as cursor:
                    datas = await cursor.fetchall()
                    results = []
                    columns = self.columns[table]
                    for data in datas:
                        results.append(dict(zip(columns, data)))
                    return results
