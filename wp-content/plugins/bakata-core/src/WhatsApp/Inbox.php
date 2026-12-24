<?php
declare(strict_types=1);
namespace Bakata\Core\WhatsApp;

/** Read model of the operator inbox: who is waiting, what was really sent and what is only a draft. */
final class Inbox
{
    /** SQL condition for conversation alias `c`: open, and the customer's last message has no effective answer yet. */
    public static function waitingSql(Db $db): string
    {
        $messages=$db->table('messages');$outbox=$db->table('outbox');$dead="('failed','blocked','cancelled')";
        return "c.status='open' AND EXISTS(SELECT 1 FROM $messages i WHERE i.conversation_id=c.id AND i.direction='in'"
            ." AND NOT EXISTS(SELECT 1 FROM $messages n WHERE n.conversation_id=c.id AND n.direction='in' AND n.id>i.id)"
            // A draft is not an answer, and neither is a message that was blocked or failed.
            ." AND NOT EXISTS(SELECT 1 FROM $messages r LEFT JOIN $outbox o ON o.id=r.outbox_id WHERE r.conversation_id=c.id AND r.direction='out' AND r.id>i.id"
            ." AND r.status<>'suggested' AND COALESCE(o.status,r.status) NOT IN $dead)"
            // Auto-replies keep their message as a draft: the outbox row says whether it was really queued.
            ." AND NOT EXISTS(SELECT 1 FROM $outbox a WHERE a.contact_id=c.contact_id AND a.conversation_id=c.id AND a.source='agent' AND a.created_at>=i.created_at AND a.status NOT IN $dead))";
    }
}
