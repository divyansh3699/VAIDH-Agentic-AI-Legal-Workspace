import argparse,json
from vaidh.story import Story
if __name__=="__main__":
 p=argparse.ArgumentParser();p.add_argument("--strategy",choices=["reactive","proactive","adaptive"],default="adaptive");a=p.parse_args()
 s=Story(strategy=a.strategy);r=s.run();print(json.dumps({"completed":r["completed"],"events":len(r["state"]["events_applied"]),"receipts":r["state"]["receipts"],"saved_run":str(s.folder),"usage":r["usage"]},indent=2))
