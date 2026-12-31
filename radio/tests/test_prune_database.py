import io
from contextlib import redirect_stdout
from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from radio.models import Incident, System, TalkGroup, Transmission


class PruneDatabaseTests(TestCase):
    """
    Each system has one 10 day old and one current transmission
    """
    @classmethod
    def setUpTestData(cls):
        default = System.objects.get(pk=0)  # Added via a migration
        fire = System.objects.create(pk=7, name='County Fire')
        cls.old = {}
        cls.recent = {}
        for system in (default, fire):
            tg = TalkGroup.objects.create(dec_id=100, alpha_tag='Test TG', system=system)
            cls.old[system.pk] = cls.add_transmission(tg, days_old=10)
            cls.recent[system.pk] = cls.add_transmission(tg, days_old=0)
        cls.everything = {*cls.old.values(), *cls.recent.values()}

    def setUp(self):
        # SQLite can not VACUUM inside the transaction TestCase runs in
        patcher = mock.patch('radio.management.commands.prune_database.vacuum_sqlite')
        self.vacuum = patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def add_transmission(tg, days_old):
        # bulk_create skips the post_save signal, which needs a channel layer
        return Transmission.objects.bulk_create([Transmission(
            start_datetime=timezone.now() - timedelta(days=days_old),
            audio_file='test',
            talkgroup=tg.dec_id,
            talkgroup_info=tg,
            system=tg.system,
            freq=0,
        )])[0].slug

    def prune(self, *args):
        # Pass options as strings so they go through the argument parser
        out = io.StringIO()
        with redirect_stdout(out):
            call_command('prune_database', '--days', '5', *args)
        return out.getvalue()

    def assertRemaining(self, expected):
        self.assertEqual(set(Transmission.objects.values_list('slug', flat=True)), set(expected))

    def assertRejected(self, message, *args):
        with self.assertRaisesMessage(CommandError, message):
            self.prune(*args)
        self.assertRemaining(self.everything)

    def test_all_systems(self):
        out = self.prune()
        self.assertIn('System: all systems', out)
        self.assertRemaining(self.recent.values())

    def test_sysname(self):
        out = self.prune('--sysname', 'County Fire')
        self.assertIn('Pruning 1 transmissions older than 5 days from #7 - County Fire.', out)
        self.assertRemaining(self.everything - {self.old[7]})

    def test_sysnum(self):
        out = self.prune('--sysnum', '7')
        self.assertIn('System: #7 - County Fire', out)
        self.assertRemaining(self.everything - {self.old[7]})

    def test_sysnum_zero_is_not_all_systems(self):
        self.prune('--sysnum', '0')
        self.assertRemaining(self.everything - {self.old[0]})

    def test_sysnum_without_name(self):
        System.objects.filter(pk=7).update(name='')
        self.assertIn('System: #7 - (no name)', self.prune('--sysnum', '7'))

    def test_invalid_system(self):
        self.assertRejected('System "county fire" was not a valid system', '--sysname', 'county fire')
        self.assertRejected('System "" was not a valid system', '--sysname', '')
        self.assertRejected('System #99 was not a valid system', '--sysnum', '99')
        self.assertRejected('System #99 was not a valid system', '--sysnum', '99', '--dry-run')

    def test_invalid_arguments(self):
        self.assertRejected('expected one argument', '--sysname')
        self.assertRejected('expected one argument', '--sysnum')
        self.assertRejected('expected one argument', '--sysname', '--dry-run')
        self.assertRejected('invalid int value', '--sysnum', 'abc')
        self.assertRejected('not allowed with argument', '--sysname', 'County Fire', '--sysnum', '7')

    def test_dry_run_all_systems(self):
        out = self.prune('--dry-run')
        self.assertIn('System: all systems', out)
        self.assertIn('DRY RUN: would prune 2 transmissions older than 5 days', out)
        self.assertRemaining(self.everything)

    def test_dry_run_one_system(self):
        out = self.prune('--sysnum', '7', '--dry-run')
        self.assertIn('System: #7 - County Fire', out)
        self.assertIn('DRY RUN: would prune 1 transmissions older than 5 days', out)
        self.assertRemaining(self.everything)

    def add_incident(self, name, *slugs):
        incident = Incident.objects.create(name=name)
        incident.transmissions.set(Transmission.objects.filter(slug__in=slugs))
        return incident

    def test_dry_run_lists_affected_incidents(self):
        both = self.add_incident('Both systems', *self.everything)
        fire = self.add_incident('Fire only', self.old[7])
        self.add_incident('Recent only', self.recent[7])

        out = self.prune('--dry-run')
        self.assertIn('Affected incidents:', out)
        self.assertIn('#%s - Both systems: would lose 2 of 4 transmissions' % both.pk, out)
        self.assertIn('#%s - Fire only: would lose 1 of 1 transmissions' % fire.pk, out)
        self.assertNotIn('Recent only', out)

        out = self.prune('--sysnum', '0', '--dry-run')
        self.assertIn('#%s - Both systems: would lose 1 of 4 transmissions' % both.pk, out)
        self.assertNotIn('Fire only', out)

        self.assertRemaining(self.everything)
        self.assertEqual(both.transmissions.count(), 4)

    def test_dry_run_without_affected_incidents(self):
        self.add_incident('Recent only', self.recent[7])
        self.assertNotIn('ncident', self.prune('--dry-run'))

    def test_vacuum_only_on_sqlite_prune(self):
        engine = 'radio.management.commands.prune_database.db_engine'
        with mock.patch(engine, 'postgresql'):
            self.prune()
        with mock.patch(engine, 'sqlite'):
            self.prune('--dry-run')
            self.vacuum.assert_not_called()
            self.prune()
        self.vacuum.assert_called_once_with()
