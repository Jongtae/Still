"""#1514: one name in two counties of one province is ambiguous; an old kept place geocode is resolved again.

Live 2026-12-04: a saved home place's short name matched two places in one province, the first was used
and kept, and every later weather read for the place used another county's coordinates.  Real weather
tool, current-context store and capability path, with the fake geocoder of #1186.  No network.
"""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from personal_agent.context_observations import ContextObservations
from personal_agent.local_tools import PLACE_RESOLVER_REVISION

from test_saved_place_geocode_1186 import SavedPlaceResolutionTests, place, tools_with


class CountyAmbiguityTests(unittest.TestCase):
    def test_one_name_in_two_counties_of_one_province_is_reported_not_guessed(self):
        first = place('Hilltop', 'Southland', 'Farcounty', 10.0, 10.0)
        second = place('Hilltop', 'Southland', 'Homecounty', 1.0, 1.0)
        tools, forecasts = tools_with({'Hilltop': [first, second]})
        with self.assertRaises(ValueError) as caught:
            tools.weather('Hilltop')
        self.assertIn('Farcounty', str(caught.exception))
        self.assertIn('Homecounty', str(caught.exception))
        self.assertEqual(forecasts, [])

    def test_the_county_named_in_the_asked_text_still_picks_its_place(self):
        first = place('Hilltop', 'Southland', 'Farcounty', 10.0, 10.0)
        second = place('Hilltop', 'Southland', 'Homecounty', 1.0, 1.0)
        tools, forecasts = tools_with({'Hilltop': [first, second]})
        tools.weather('Hilltop Homecounty')
        self.assertEqual(forecasts, [(1.0, 1.0)])

    def test_two_entries_of_one_county_are_one_place(self):
        a = place('Hilltop', 'Southland', 'Homecounty', 1.0, 1.0)
        b = place('Hilltop', 'Southland', 'Homecounty', 1.01, 1.01)
        tools, forecasts = tools_with({'Hilltop': [a, b]})
        tools.weather('Hilltop')
        self.assertEqual(forecasts, [(1.0, 1.0)])


class OldKeptGeocodeTests(SavedPlaceResolutionTests):
    def test_a_geocode_kept_by_the_old_rule_is_resolved_again_and_replaced(self):
        memory_id = self.resolve()['memory_id']
        with self.store.db() as db:
            # What the earlier rule kept: another county's coordinates, with no resolver revision.
            db.execute("INSERT INTO place_resolutions VALUES (?,?,?,?,?,?,NULL)",
                       (memory_id, 'profile.place.home', 10.0, 10.0, '{"name": "Hilltop"}', 1.0))
        self.assertEqual(self.resolve()['source']['resolved'], 'by_name')
        self.assertEqual(self.weather()['location']['admin1'], 'Southland')
        kept = self.resolve()
        self.assertEqual((kept['source']['resolved'], kept['latitude'], kept['longitude']), ('kept', 1.23, 2.35))
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT resolver FROM place_resolutions').fetchone()[0], PLACE_RESOLVER_REVISION)

    def test_a_current_kept_geocode_is_not_replaced(self):
        memory_id = self.resolve()['memory_id']
        self.weather()
        self.context.keep_place_resolution(self.ref, memory_id, self.far)
        self.assertEqual((self.resolve()['latitude'], self.resolve()['longitude']), (1.23, 2.35))


class StoreUpgradeTests(unittest.TestCase):
    def test_a_store_made_before_the_revision_gains_the_column_and_keeps_its_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'old.db'
            db = sqlite3.connect(path)
            db.execute('CREATE TABLE place_resolutions(memory_id TEXT PRIMARY KEY, memory_key TEXT NOT NULL, '
                       'latitude REAL NOT NULL, longitude REAL NOT NULL, region_json TEXT NOT NULL, '
                       'resolved_at REAL NOT NULL)')
            db.execute("INSERT INTO place_resolutions VALUES ('m','profile.place.home',1,2,'{}',3)")
            db.execute('CREATE TABLE memories(id TEXT PRIMARY KEY)')
            db.commit()
            db.close()

            class Store:
                def db(self):
                    connection = sqlite3.connect(path)
                    connection.row_factory = sqlite3.Row
                    return connection

            ContextObservations(Store())
            db = sqlite3.connect(path)
            self.assertEqual(db.execute('SELECT memory_id, resolver FROM place_resolutions').fetchall(), [('m', None)])
            db.close()


if __name__ == '__main__':
    unittest.main()
