<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

/** Own tables only; WooCommerce orders remain the commercial source of truth. */
final class AnalyticsStore
{
    public const VERSION = 1;
    public function __construct(private object $db, private string $prefix) {}

    public function table(string $name): string { return $this->prefix . 'bakata_analytics_' . $name; }

    public function migrate(): void
    {
        $events = $this->table('events');
        $sql = "CREATE TABLE IF NOT EXISTS {$events} (id bigint unsigned NOT NULL AUTO_INCREMENT,
            event_id char(32) NOT NULL, fingerprint char(64) NOT NULL, event_name varchar(40) NOT NULL,
            event_source varchar(20) NOT NULL, occurred_at bigint unsigned NOT NULL, attributes longtext NOT NULL,
            created_at datetime NOT NULL, PRIMARY KEY(id), UNIQUE KEY event_id(event_id), KEY occurred_at(occurred_at))";
        if (method_exists($this->db, 'query')) $this->db->query($sql);
    }

    /** Returns false for an identical or conflicting retry; never overwrites first receipt. */
    public function record(Event $event): bool
    {
        $table = $this->table('events');
        $data = ['event_id' => $event->eventId, 'fingerprint' => $event->fingerprint(), 'event_name' => $event->name->value,
            'event_source' => $event->source->value, 'occurred_at' => $event->occurredAt,
            'attributes' => json_encode($event->attributes, JSON_THROW_ON_ERROR), 'created_at' => gmdate('Y-m-d H:i:s')];
        if (!method_exists($this->db, 'insert')) return false;
        return $this->db->insert($table, $data, ['%s','%s','%s','%s','%d','%s','%s']) === 1;
    }

    /** Aggregate only the local event ledger; distinguish read failure from zero rows.
     * No attributes, transaction references, customer data or monetary totals are read.
     */
    public function observedCounts(int $since, int $until): ?array
    {
        if ($since <= 0 || $until <= $since || !method_exists($this->db,'prepare') || !method_exists($this->db,'get_results')) return null;
        $sql=$this->db->prepare("SELECT event_name, COUNT(*) AS total FROM {$this->table('events')} WHERE occurred_at >= %d AND occurred_at < %d GROUP BY event_name",$since,$until);
        if (!is_string($sql) || $sql==='') return null;
        $rows=$this->db->get_results($sql,ARRAY_A);
        if (!is_array($rows) || !empty($this->db->last_error)) return null;
        $counts=array_fill_keys(array_map(static fn(EventName $name):string=>$name->value,EventName::cases()),0);
        $seen=[];
        foreach ($rows as $row) {
            $name=$row['event_name']??null;$total=$row['total']??null;
            if (!is_string($name)||!array_key_exists($name,$counts)||isset($seen[$name])
                || (!is_int($total)&&!(is_string($total)&&ctype_digit($total)))
                || (int)$total<0) return null;
            $seen[$name]=true;$counts[$name]=(int)$total;
        }
        return $counts;
    }

    public function summary(int $since = 0): array
    {
        $empty = ['events'=>0,'page_views'=>0,'orders'=>0,'purchases'=>0,'refunds'=>0,'value_minor'=>0];
        if (!method_exists($this->db, 'get_results')) return $empty;
        $where = $since > 0 ? $this->db->prepare(' WHERE occurred_at >= %d', $since) : '';
        $rows = $this->db->get_results("SELECT event_name, COUNT(*) AS total FROM {$this->table('events')}{$where} GROUP BY event_name", ARRAY_A);
        foreach (is_array($rows) ? $rows : [] as $row) {
            $name = (string)($row['event_name'] ?? ''); $total = (int)($row['total'] ?? 0); $empty['events'] += $total;
            if ($name === EventName::PageView->value) $empty['page_views'] += $total;
            if ($name === EventName::OrderPlaced->value) $empty['orders'] += $total;
            if ($name === EventName::Purchase->value) $empty['purchases'] += $total;
            if ($name === EventName::Refund->value) $empty['refunds'] += $total;
        }
        return $empty;
    }
}
