import os
import sys
from datetime import datetime
from datetime import timedelta
import json
import pytz

from django.core.management.base import BaseCommand, CommandError
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from radio.models import *
from django.db import transaction,connection
from django.db.models import Count

db_name = connection.settings_dict['NAME']
db_engine = connection.vendor
print('db_name is "%s"' % db_name)
print('db_engine is "%s"' % db_engine)

class Command(BaseCommand):
    help = 'Prune transmisison table'

    def add_arguments(self, parser):
        parser.add_argument(
            '--days',
            type=int,
            #action='store_true',
            #dest='source',
            default=5,
            help='Set the number of days older than to prune',
        )
        system_group = parser.add_mutually_exclusive_group()
        system_group.add_argument(
            '--sysname',
            help='Only prune the system with this name (case-sensitive)',
        )
        system_group.add_argument(
            '--sysnum',
            type=int,
            help='Only prune the system with this number',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show what would be pruned without deleting anything',
        )

    def handle(self, *args, **options):
        print('You passed in {}'.format(options['days']))
        purge_trans(options)


def get_system(options):
    ''' Return the System picked on the command line, None means all systems '''
    sysname = options['sysname']
    sysnum = options['sysnum']
    # Compare to None, system 0 is valid and an empty name must not mean all systems
    if sysname is not None:
        lookup = {'name': sysname}
        error = 'System "{}" was not a valid system'.format(sysname)
    elif sysnum is not None:
        lookup = {'pk': sysnum}
        error = 'System #{} was not a valid system'.format(sysnum)
    else:
        return None
    try:
        return System.objects.get(**lookup)
    except System.DoesNotExist:
        print('Valid systems')
        for system in System.objects.order_by('pk'):
            print(system_label(system))
        raise CommandError(error)


def system_label(system):
    if system is None:
        return 'all systems'
    return '#{} - {}'.format(system.pk, system.name or '(no name)')


def print_affected_incidents(transmissions):
    ''' List incidents that would lose any of these transmissions '''
    affected = Incident.objects.filter(transmissions__in=transmissions)
    affected = affected.annotate(prune_count=Count('transmissions')).order_by('name')
    if not affected:
        return
    # Needs its own query, the filter above also limits what Count sees
    totals = dict(Incident.objects.filter(pk__in=[incident.pk for incident in affected])
                  .annotate(total=Count('transmissions')).values_list('pk', 'total'))
    print('Affected incidents:')
    for incident in affected:
        print('#%s - %s: would lose %s of %s transmissions' % (
            incident.pk, incident.name, incident.prune_count, totals[incident.pk]))


def vacuum_sqlite():
    print ("Vacuuming database...")
    before = os.stat(db_name).st_size
    print ("Size before: %s bytes" % before)
    connection.cursor().execute("VACUUM")
    transaction.commit()
    after = os.stat(db_name).st_size
    print ("Size after: %s bytes" % after)
    print ("Reclaimed: %s bytes" % (before - after))


def purge_trans(options):

    days_opt = options['days']
    days_default = False
    if days_opt == -1:
        days_opt = 0
        days_default = True

    system = get_system(options)
    label = system_label(system)
    print('System: %s' % label)

    cutoff = timezone.now() - timedelta(days=days_opt)
    t = Transmission.objects.filter(start_datetime__lt=cutoff)
    if system is not None:
        t = t.filter(system=system)

    if options['dry_run']:
        cutoff_local = timezone.localtime(cutoff).strftime('%Y-%m-%d %H:%M:%S %Z')
        print('DRY RUN: would prune %s transmissions older than %s days (before %s).' % (t.count(), days_opt, cutoff_local))
        print_affected_incidents(t)
        print('DRY RUN: nothing was deleted.')
        return

    print('Pruning %s transmissions older than %s days from %s.' % (t.count(), days_opt, label))
    t.delete()
    print('Pruning complete')
    if 'sqlite' in db_engine:
        vacuum_sqlite()
