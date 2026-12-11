<?php
declare(strict_types=1);
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Store.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/WhatsApp/Policy.php';
use Bakata\Core\WhatsApp\{Config,FixedClock,PdoDb,Policy,Store};

function co(bool $ok,string $label):void{if(!$ok)throw new RuntimeException('BCC settings: '.$label);}
function local(string $when): \DateTimeImmutable { return new \DateTimeImmutable($when,new \DateTimeZone('America/Bogota')); }
function policy(Config $config): Policy { return new Policy(new Store(PdoDb::memory(),new FixedClock(1700000000),$config),$config,new FixedClock(1700000000)); }

// Defaults preserve the documented Colombian window.
$default=new Config();
co($default->get('tone')==='neutral'&&$default->get('attention_window')==='colombia','safe defaults');
co($default->minutes('07:30')===450,'minute helper');
$p=policy($default);
co($p->withinAttentionWindow(local('2023-11-14 09:00'))===true,'Tuesday inside');
co($p->withinAttentionWindow(local('2023-11-14 20:00'))===false,'Tuesday after hours');
co($p->withinAttentionWindow(local('2023-11-18 09:00'))===true,'Saturday inside');
co($p->withinAttentionWindow(local('2023-11-18 16:00'))===false,'Saturday after hours');
co($p->withinAttentionWindow(local('2023-11-19 09:00'))===false,'Sunday closed');
co($p->withinAttentionWindow(local('2023-12-25 09:00'))===false,'holiday closed');

// Custom weekday hours.
$custom=new Config(['attention_start'=>'08:00','attention_end'=>'10:00']);
$p=policy($custom);
co($p->withinAttentionWindow(local('2023-11-14 09:00'))===true,'custom inside');
co($p->withinAttentionWindow(local('2023-11-14 10:00'))===false,'custom end is exclusive');

// Always-open mode overrides days and holidays by explicit configuration.
$always=new Config(['attention_window'=>'always']);
co(policy($always)->withinAttentionWindow(local('2023-12-25 03:00'))===true,'always open');

// Invalid values are rejected and normalized.
$dirty=new Config(['tone'=>'evil','attention_window'=>'sometimes','attention_start'=>'25:99',
    'attention_end'=>'08:00:30','attention_saturday_start'=>'18:00','attention_saturday_end'=>'09:00']);
co($dirty->get('tone')==='neutral'&&$dirty->get('attention_window')==='colombia','invalid enums reset');
co($dirty->get('attention_start')==='07:00'&&$dirty->get('attention_end')==='08:00','invalid/seconds times normalized or reset');
co($dirty->get('attention_saturday_start')==='08:00'&&$dirty->get('attention_saturday_end')==='15:00','inverted range resets');

// Tone only decorates optional AI prompts; it never changes grounding.
co(str_contains($default->toneInstruction(),'neutral'),'neutral instruction');
co(str_contains((new Config(['tone'=>'friendly']))->toneInstruction(),'cercano'),'friendly instruction');
co(str_contains((new Config(['tone'=>'formal']))->toneInstruction(),'formal'),'formal instruction');

echo "BCC settings: OK\n";
