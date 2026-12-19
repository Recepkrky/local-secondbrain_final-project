import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.embedding import fulltext


@unittest.skipUnless(fulltext.AVAILABLE, "SQLite older than 3.43")
class FullTextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as connection:
            fulltext.create(connection)
        self.sessions = sessionmaker(bind=self.engine)

    def test_write_rank_remove(self) -> None:
        with self.sessions.begin() as db:
            fulltext.write(db, [(1, "Apriori ve FP-Growth karşılaştırması"), (2, "Soup recipes"),
                                (3, "Sınıflandırma algoritmaları")])
        with self.sessions() as db:
            words, trigrams = fulltext.keyword_ranks(db, "apriori algoritma")
            self.assertEqual(words, [1])          # whole words: "algoritma" is not "algoritmaları"
            self.assertEqual(set(trigrams), {1, 3})  # prefixes: suffixed forms match
            self.assertEqual(fulltext.keyword_ranks(db, '" OR x'), [[], []])  # quotes and one-letter words
        with self.sessions.begin() as db:
            fulltext.remove(db, [1])
        with self.sessions() as db:
            self.assertEqual(fulltext.indexed_ids(db), {2, 3})

    def test_fuse_rewards_agreement(self) -> None:
        self.assertEqual(fulltext.fuse([[1, 2, 3], [3, 1], [3]])[:2], [3, 1])
        self.assertEqual(fulltext.fuse([]), [])

    def test_not_ready_without_tables(self) -> None:
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with sessionmaker(bind=engine)() as db:
            self.assertFalse(fulltext.ready(db))
            self.assertEqual(fulltext.keyword_ranks(db, "x y"), [])
            fulltext.write(db, [(1, "ignored")])  # no tables: a no-op
