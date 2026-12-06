from pathlib import Path
import unittest
from intelligence.research_live_launcher import RuntimeBinding,create_arguments


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.binding=RuntimeBinding("pilot-ci",1795749000,"sha256:"+"a"*64,"b"*64,
            "sha256:"+"c"*64,"d"*64,"sha256:"+"e"*64,"f"*64,"1"*64,
            Path("/private/pilot"),Path("/private/pilot/pki/client"),"2"*64)
        self.scope={"run":"pilot-ci","store":"7","page":2,"until":1795749000,"attempt":"a"*32}

    def test_fixed_nonsecret_command(self):
        a=create_arguments(self.binding,self.scope,3)
        self.assertEqual(a[-5:],["page","pilot-ci","7","2","a"*32])
        self.assertIn("container:"+"b"*64,a)
        self.assertIn("--read-only",a)
        self.assertIn("--log-driver",a)
        self.assertEqual(a[a.index("--log-driver")+1],"none")
        self.assertEqual(a.count("--mount"),3)
        self.assertTrue(all(a[i+1].endswith(",readonly") for i,x in enumerate(a) if x=="--mount"))
        self.assertNotIn("--privileged",a)
        self.assertNotIn("--tty",a)

    def test_scope_mutations_denied(self):
        for change in ({"run":"pilot-other"},{"page":4},{"page":True},{"store":"0"},{"attempt":"not-a-nonce"},{"until":1}):
            with self.assertRaises(ValueError):
                create_arguments(self.binding,dict(self.scope,**change),3)

if __name__=="__main__":unittest.main()
