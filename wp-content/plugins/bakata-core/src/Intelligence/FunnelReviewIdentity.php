<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

use RuntimeException;

/** Isolated CI identity boundary. No route, persistence or commercial authority. */
final class FunnelReviewIdentity
{
    private const ACTIONS=['accept-for-fixture-review','reject','defer'];

    private static function guard(): int
    {
        if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES')!=='1'
            || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),['localhost','127.0.0.1'],true)
            || !is_user_logged_in() || !current_user_can('manage_options')
            || !current_user_can('edit_products') || get_current_user_id()<1) {
            throw new RuntimeException('Isolated authorized WordPress principal required.');
        }
        return get_current_user_id();
    }

    private static function digest(string $value): void
    {
        if (!preg_match('/\A[0-9a-f]{64}\z/D',$value)) throw new RuntimeException('Invalid preview reference.');
    }

    private static function canonical(array $value): string
    {
        foreach ($value as &$item) {
            if (is_array($item)) $item=json_decode(self::canonical($item),true,32,JSON_THROW_ON_ERROR);
        }
        unset($item);
        if (!array_is_list($value)) ksort($value,SORT_STRING);
        return json_encode($value,JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_LINE_TERMINATORS);
    }

    public static function nonceAction(string $digest,string $candidate,string $action): string
    {
        self::digest($digest);
        if (!preg_match('/\Asynthetic:dropify:7:[1-9][0-9]{0,29}\z/D',$candidate)
            || !in_array($action,self::ACTIONS,true)) throw new RuntimeException('Fixture review only.');
        return 'bk-bif-ci-review-v1:'.$digest.':'.$candidate.':'.$action;
    }

    /**
     * $serverPreview is supplied by the trusted CI producer, NEVER by a browser.
     * The other fields are the proposed review intent, not an approval token.
     * Nonces are CSRF protection, not single-use receipts or proof of humanity.
     */
    public static function capture(array $serverPreview,string $expectedDigest,
        string $candidate,string $action,string $nonce): array
    {
        $actor=self::guard();
        $nonceAction=self::nonceAction($expectedDigest,$candidate,$action);
        if (!wp_verify_nonce($nonce,$nonceAction)) throw new RuntimeException('Review nonce rejected.');
        $actual=$serverPreview['preview_digest']??null;
        if (!is_string($actual)||!hash_equals($expectedDigest,$actual)
            || ($serverPreview['schema']??null)!=='bakata-bif-experiment-preview-v1'
            || ($serverPreview['mode']??null)!=='synthetic'
            || ($serverPreview['provider_queries']??null)!==0) throw new RuntimeException('Invalid fixture preview.');
        foreach (['commercial_authorized','spend_authorized','execution_authorized','woo_mutation'] as $key) {
            if (($serverPreview[$key]??null)!==false) throw new RuntimeException('Commercial authority forbidden.');
        }
        $unsigned=$serverPreview;
        unset($unsigned['preview_digest']);
        $raw=self::canonical($unsigned);
        if (strlen($raw)>65536||!hash_equals($actual,hash('sha256',$raw))) throw new RuntimeException('Preview changed.');
        $rows=$serverPreview['rows']??null;
        if (!is_array($rows)||!array_is_list($rows)||count($rows)>20) throw new RuntimeException('Invalid candidate collection.');
        $selected=array_values(array_filter($rows,static fn($r)=>is_array($r)&&($r['candidate_id']??null)===$candidate));
        if (count($selected)!==1) throw new RuntimeException('Candidate outside preview.');
        $row=$selected[0];
        if (($row['approved']??null)!==false||($row['eligible_for_test']??null)!==false) throw new RuntimeException('Fixture approval forbidden.');
        if ($action==='accept-for-fixture-review' && (($serverPreview['hypothetical_budget_respected']??null)!==true
            || !is_array($row['draft']??null)||($row['campaign']['status']??null)!=='scenario-review-ready')) {
            throw new RuntimeException('Fixture not review-ready.');
        }
        return ['schema'=>'bakata-bif-ci-identity-intent-v1','mode'=>'synthetic',
            'wordpress_user_id'=>$actor,'candidate_id'=>$candidate,'action'=>$action,
            'preview_digest'=>$actual,'wordpress_principal_checked'=>true,
            'human_verified'=>false,'decision_persisted'=>false,
            'commercial_authorized'=>false,'spend_authorized'=>false,
            'execution_authorized'=>false,'woo_mutation'=>false];
    }
}
